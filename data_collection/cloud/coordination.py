"""One DynamoDB table for durable slot claims, a global lease and stop/rate gate.

The worker's configured hard Lambda timeout MUST be <=20 seconds; the lease is
40 seconds and is never stolen early. No automatic TTL/deletion is configured:
incomplete receipts may be the only surviving capture provenance.
"""

import json
import re

from data_collection.cloud.bronze import aws_code, encoded
from data_collection.config import CollectionError


def s(value):
    return {"S": str(value)}


def n(value):
    return {"N": str(value)}


class DynamoCoordinator:
    def __init__(self, client, table):
        if not isinstance(table, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{3,255}", table):
            raise CollectionError("configuration")
        self.client, self.table = client, table

    def read(self, key):
        try:
            return self.client.get_item(TableName=self.table, Key={"pk": s(key)}, ConsistentRead=True).get("Item", {})
        except Exception:
            raise CollectionError("storage") from None

    def acquire(self, slot, now, owner):
        """Atomic global gate + never-before-used slot; fail closed on uncertainty."""
        try:
            self.client.transact_write_items(TransactItems=[
                {"Update": {"TableName": self.table, "Key": {"pk": s("control")},
                    "UpdateExpression": "SET lease_until=:lease, next_start=:next, last_slot=:slot, #owner=:owner",
                    "ExpressionAttributeNames": {"#owner": "owner"},
                    "ConditionExpression": "enabled=:true AND (attribute_not_exists(failed_cycles) OR failed_cycles<:three) AND (attribute_not_exists(lease_until) OR lease_until<=:now) AND (attribute_not_exists(next_start) OR next_start<=:now) AND (attribute_not_exists(last_slot) OR last_slot<:slot)",
                    "ExpressionAttributeValues": {":true": {"BOOL": True}, ":now": n(now), ":lease": n(now + 40),
                        ":next": n(now + 25), ":slot": n(slot), ":owner": s(owner), ":three": n(3)}}},
                {"Put": {"TableName": self.table, "Item": {"pk": s(f"slot#{slot}"), "owner": s(owner),
                    "state": s("started"), "started": n(now)},
                    "ConditionExpression": "attribute_not_exists(pk)"}}])
            return "accepted"
        except Exception as error:
            if aws_code(error) == "TransactionCanceledException":
                # Cancellation may also mean capacity/internal trouble; none is
                # permission to collect. These reads improve diagnostics only.
                if self.read(f"slot#{slot}"):
                    return "duplicate"
                control = self.read("control")
                return "stopped" if control.get("enabled") != {"BOOL": True} else "busy_or_rate_limited"
            raise CollectionError("storage") from None

    def permitted(self, owner, now):
        item = self.read("control")
        try:
            return (item.get("enabled") == {"BOOL": True} and item.get("owner") == s(owner)
                    and int(item["lease_until"]["N"]) > now)
        except (KeyError, TypeError, ValueError):
            return False

    def checkpoint(self, slot, owner, feed, value):
        # Receipts include metadata only; never protobufs, credentials or URLs.
        if feed not in {"trip_updates", "vehicle_positions"}:
            raise CollectionError("configuration")
        body = encoded(value).decode()
        if len(body) > 12000:
            raise CollectionError("storage")
        try:
            # Separate small items avoid rewriting a growing combined receipt.
            self.client.put_item(TableName=self.table,
                Item={"pk": s(f"slot#{slot}#{feed}"), "owner": s(owner), "receipt": s(body)},
                ConditionExpression="attribute_not_exists(pk) OR #owner=:owner",
                ExpressionAttributeNames={"#owner": "owner"},
                ExpressionAttributeValues={":owner": s(owner)})
        except Exception:
            raise CollectionError("storage") from None

    def halt(self, owner):
        try:
            self.client.update_item(TableName=self.table, Key={"pk": s("control")},
                UpdateExpression="SET enabled=:false", ConditionExpression="#owner=:owner",
                ExpressionAttributeNames={"#owner": "owner"},
                ExpressionAttributeValues={":false": {"BOOL": False}, ":owner": s(owner)})
        except Exception:
            raise CollectionError("storage") from None

    def finish(self, slot, owner, now, *, stop=False, failed=False, outcome="complete"):
        if outcome not in {"complete", "partial", "emergency_stopped", "deadline_or_stopped",
                "storage_incomplete", "storage", "configuration", "unexpected", "payload_too_large"}:
            outcome = "unexpected"
        try:
            self.client.update_item(TableName=self.table, Key={"pk": s(f"slot#{slot}")},
                UpdateExpression="SET #state=:done, outcome=:outcome", ConditionExpression="#owner=:owner",
                ExpressionAttributeNames={"#state": "state", "#owner": "owner"},
                ExpressionAttributeValues={":done": s("finished"), ":owner": s(owner), ":outcome": s(outcome)})
            previous = self.read("control")
            failures = int(previous.get("failed_cycles", n(0))["N"]) + 1 if failed else 0
            values = {":owner": s(owner), ":now": n(now), ":failures": n(failures)}
            expression = "SET lease_until=:now, failed_cycles=:failures"
            if stop:
                expression += ", enabled=:false"
                values[":false"] = {"BOOL": False}
            self.client.update_item(TableName=self.table, Key={"pk": s("control")},
                UpdateExpression=expression, ConditionExpression="#owner=:owner",
                ExpressionAttributeNames={"#owner": "owner"}, ExpressionAttributeValues=values)
        except Exception:
            raise CollectionError("storage") from None

    def receipts(self, slot):
        try:
            result = []
            for feed in ("trip_updates", "vehicle_positions"):
                item = self.read(f"slot#{slot}#{feed}")
                if "receipt" in item:
                    result.append(json.loads(item["receipt"]["S"]))
            return result
        except (KeyError, ValueError, TypeError):
            raise CollectionError("storage") from None


class SSMSecret:
    """Standard SecureString, freshly retrieved once per cycle; no .env loading.

    At two requests/minute this stays below standard throughput. No warm-cache
    assumption is necessary in the cost estimate or credential rotation policy.
    """

    def __init__(self, client, parameter):
        if not isinstance(parameter, str) or not re.fullmatch(r"/[A-Za-z0-9_./-]{1,200}", parameter):
            raise CollectionError("configuration")
        self.client, self.parameter = client, parameter

    def get(self):
        try:
            result = self.client.get_parameter(Name=self.parameter, WithDecryption=True)["Parameter"]
            value = result["Value"]
            if (result["Type"] != "SecureString" or not isinstance(value, str) or not 1 <= len(value) <= 512
                    or any(ord(char) < 33 or ord(char) > 126 for char in value)):
                raise ValueError
            return value
        except Exception:
            raise CollectionError("configuration") from None
