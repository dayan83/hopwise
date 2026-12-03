# SAM transform correction and preparation recovery — 21B.3C.2A

> **Historical increment notes.** These sections preserve the design, permission
> findings and approval boundaries at the time they were written. They are not
> current AWS state or authorisation to repeat a previous operation. See the
> [current deployment and operations guide](data_collection_operations.md) for
> the verified 3 December milestones and reusable procedures. Account-specific
> policy bundles, captures and execution evidence remain local and untracked.


**Historical recovery guide.** C2B subsequently succeeded; preserve its existing
available change set. For the C2C metadata-read correction and next deployment
gates use the [execution-readiness guide](data_collection_execution_readiness.md).
Do not repeat the upload or CREATE recovery steps below for an IAM-only change.

**Local preparation only. No AWS changes or recovery request is authorised by
this document.** The owner approved exactly one new execution-role statement.
Do not rerun the original upload/bootstrap commands or alter runtime permissions.

## Correction and evidence

The previous CREATE change-set request was accepted, but SAM expansion failed:
the assumed `hopwise-research-cloudformation` role could not perform
`cloudformation:CreateChangeSet` on the AWS-managed Sydney SAM transform.
This permission is documented in the
[CloudFormation IAM guide, policy-resources example 2](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/control-access-with-iam.html).

The canonical generator is `data_collection/deployment/iam.py`; the reusable
output is `infra/bronze/iam/cloudformation-resources.json`. The only additional
statement is:

```json
{
  "Sid": "AllowReviewedSydneySAMTransform",
  "Effect": "Allow",
  "Action": ["cloudformation:CreateChangeSet"],
  "Resource": "arn:aws:cloudformation:ap-southeast-2:aws:transform/Serverless-2016-10-31"
}
```

The one-element Action array follows the existing generator convention and is
equivalent to the approved string Action. The `aws` account segment identifies
the AWS-managed transform: do not replace it with the customer's account ID.
This adds no stack ARN, execution action, wildcard action or other region.
All thirteen preceding statements remain unchanged. The planner's explicit
execution/direct-stack/IAM denies and all runtime boundaries/trust remain intact.

The original `build/bronze/owner21b3c1/` bundle and checksums are historical
evidence. **Do not edit them.** The separately timestamped correction bundle is
identified by `build/bronze/correction21b3c2a-current.txt`. Its `iam/` directory
contains complete rendered policies; `semantic-diff.json`, `POLICY_DIFF.patch`,
`validation.json` and `SHA256SUMS.json` document the exact correction. The bundle
includes a pinned artifact/failed-change-set receipt and recovery proposal.
Account-specific output remains ignored and local.

## Manual owner action — not performed during local preparation

1. In VS Code, open the correction bundle's **complete**
   `iam/cloudformation-resources.json`. Check its checksum and semantic diff.
   Do not paste the account-independent `ACCOUNT_ID` template or just the added
   statement over the complete policy.
2. Sign into the approved AWS account with the authorised owner identity. Open
   **IAM → Roles → hopwise-research-cloudformation → Permissions**. Verify the
   role ARN against the bundle's `iam/setup.json`.
3. Locate the inline policy **bronze-resources**. Choose **Edit → JSON** and
   replace its full JSON with the revised complete account-specific document.
   Review the change before saving. Only the Sydney SAM transform Allow should
   be new. Stop if existing content differs from the preserved before document.
4. Keep the inline policy name **bronze-resources**. Do not add a managed policy,
   attach AdministratorAccess, edit `bronze-runtime-roles`, modify the trust,
   change the planner, or change any boundary. Review/save is an owner IAM write,
   not an operation performed or automatically authorised by this local task.
5. Reopen the saved policy, compare all fourteen statements with the corrected
   file, and confirm the second inline policy and trust are unchanged. Retain a
   dated owner confirmation; do not export credentials. Existing restricted
   developer reads may still be denied: owner confirmation is separate evidence.
6. Explicitly approve **21B.3C.2B preparation only** before any retry. This is not
   approval to execute a change set, invoke Lambda or configure live GTFS keys.

## Recovery proposal — separate approval and fresh reads required

The correction bundle's `RECOVERY_PLAN.md` and `NEXT_STEPS.ps1.txt` contain the
exact account-specific receipts and proposed command. They must not be executed
during 21B.3C.2A. The intended recovery has **no artifact upload**:

1. Use only profile `hopwise`, explicit `ap-southeast-2`, and one SDK/CLI attempt.
   Revalidate the exact non-root developer ARN/account and Sydney region. Check
   account concurrency/headroom and whether any unintended resources now exist.
   Stop on auth errors, denied required reads or unexpected state.
2. Verify the exact existing S3 **version** with HeadObject, expected bucket owner
   and checksum mode enabled. Compare its SHA256, size, version and AES256 with
   the previous successful upload receipt. Also verify local ZIP, original built
   template, published-template and parameter-file hashes. No rebuild/rebinding,
   put-object, deletion, new static upload or fallback object is required.
3. Describe the exact recorded stack ID and failed change-set ARN. Require the
   same stack in `REVIEW_IN_PROGRESS`, no deployed resource inventory, and the
   preserved failed change set. Review ListChangeSets for intervening activity;
   do not cancel/delete anything. Require fresh owner confirmation that the
   reviewed correction is the only applied IAM change.
4. Propose a uniquely named **CREATE** change set using the same stack name,
   execution role, existing published template, parameters and capabilities.
   Leave collection, queue and schedule false, no reserved concurrency, no live
   key and no benchmark window. Submit only once after explicit C2B approval.
5. Use bounded read-only status polling. Require `CREATE_COMPLETE` and
   `ExecutionStatus=AVAILABLE`. Preserve the original failed change set. If a
   request fails or times out, report the partial/unknown state; do not retry
   blindly, switch to UPDATE, relax IAM or perform cleanup.
6. Retrieve Original and Processed templates, all paginated changes, and stack
   status. Require the same stack ID and `REVIEW_IN_PROGRESS`, exactly the
   twenty-three reviewed resource additions, no changes/removals/replacements,
   exact artifact version in all three functions, exact named roles/boundaries/
   trusts and disabled gates. Compare the cloud transformation with local
   expected inventory; investigate differences rather than assuming equivalence.
7. Stop for owner review. Execution is a separate 21B.3C.3 gate; Linux imports
   remain unverified until the later credential-free synthetic Lambda test.

### Can the REVIEW_IN_PROGRESS record be reused?

AWS documents that CREATE preparation makes an unexecuted stack record without
resources, and that a failed preparation can be corrected with a new change set.
See [CreateChangeSet](https://docs.aws.amazon.com/AWSCloudFormation/latest/APIReference/API_CreateChangeSet.html)
and [creating a stack using a change set](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/cfn-console-create-stack.html).
The recovery proposes CREATE for this **unexecuted creation record**, not UPDATE
of a deployed stack. Reuse is conditional on fresh state and actual service
acceptance; it was not tested in this local task. General API guidance forbidding
CREATE for an already-created stack must not be used to silently choose UPDATE.
If AWS rejects reuse, stop and retain the exact error. No deletion requirement
has been established; any proposed failed-change-set or stack-record deletion
needs a separate justification and owner approval.

## Review limits

Offline action-name/scope/condition checks and inventory-to-permission review are
not IAM simulation. The local public service-reference snapshots can miss
implicit resource-provider actions or effective account restrictions. The
generic action table lists stack resources for CreateChangeSet but does not
fully describe the managed-transform special case; the explicit CloudFormation
IAM guide and observed denial establish this correction.

No additional definite permission gap was identified in the scoped review.
One **suspected provider-dependent gap** is recorded separately: the public
[AWS-owned LogGroup provider schema](https://github.com/aws-cloudformation/aws-cloudformation-resource-providers-logs/blob/master/aws-logs-loggroup/aws-logs-loggroup.json)
lists legacy `logs:TagLogGroup` for creation and `logs:ListTagsLogGroup` for
read/list (and `logs:UntagLogGroup` for updates). The reviewed execution-role
policy instead grants `TagResource`, `ListTagsForResource` and `UntagResource`.
These are distinct IAM actions. The public schema does not establish the provider
version currently deployed in Sydney, and the modern CreateLogGroup API accepts
[TagResource or TagLogGroup permission](https://docs.aws.amazon.com/AmazonCloudWatchLogs/latest/APIReference/API_CreateLogGroup.html)
for tags. Therefore this is not a confirmed deployment failure, but legacy
read/tag calls could still be denied. No legacy grants were added. Resolve with
separate provider-version/owner review or concrete controlled-deployment evidence;
stop on a denial rather than expanding permissions automatically.

Layer/VPC/custom-KMS/capacity-provider/runtime-association permissions are not
blanket additions: those options are not specified by the reviewed template.
Retained roles/data intentionally limit rollback/deletion capabilities; do not
broaden cleanup permissions speculatively. Unexpected provider requests, account
policies, eventual consistency and Linux execution remain validation limits.

**Conditional GO to request a preparation retry** after owner policy application,
confirmation, explicit C2B approval and fresh checks; **NO-GO to execute or collect**.
Budget acceptance does not create a spending cap or imply credit eligibility.
