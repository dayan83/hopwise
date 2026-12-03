# Bronze collector deployment runbook - 21B.3B.2

> **Historical increment notes.** These sections preserve the design, permission
> findings and approval boundaries at the time they were written. They are not
> current AWS state or authorisation to repeat a previous operation. See the
> [current deployment and operations guide](data_collection_operations.md) for
> the verified 3 December milestones and reusable procedures. Account-specific
> policy bundles, captures and execution evidence remain local and untracked.


**Current C3C local preparation:** C3B recovery failed on qualified async-config
Delete. The stack is last known UPDATE_FAILED/DispatcherAsyncConfig DELETE_FAILED,
original22 resources preserved. Use the [second-recovery guide](data_collection_second_recovery.md).
All earlier execution/recovery requests are consumed; no AWS action is authorized
by this local correction. Effective template is unchanged; the new Original-stage
baseline needs explicit review, not a silent replacement of the historical FAIL.

**Current 21B.3C.3A preparation:** the approved C3 execution reached CREATE_FAILED
with 22 completed resources and DispatcherAsyncConfig denied on its `$LATEST`
ARN. Do **not** repeat ExecuteChangeSet or any upload/CREATE/rollback instructions
below. Use the [local correction and preserved-stack recovery guide](data_collection_preserved_recovery.md).
No IAM application or recovery is authorized by this preparation document.

**Historical 21B.3C.2C readiness:** C2B prepared an available23-addition change set;
do not repeat the historical upload/CREATE instructions. The local three-read
CloudWatch Logs correction and next gated execution procedure are in the
[execution-readiness guide](data_collection_execution_readiness.md). Reuse the
existing successful set after owner policy application, separate execution-identity
setup and fresh checks; no AWS action or execution is approved by this local task.
Earlier preparation/recovery sections below are historical instructions.

**21B.3C.2A correction:** the previous immutable ZIP upload was verified, but
CREATE change-set preparation failed on the service role's missing Sydney SAM
transform permission. See the [targeted correction and recovery guide](data_collection_sam_recovery.md)
before using the historical commands below. Keep the original owner bundle,
failed change set and `REVIEW_IN_PROGRESS` record. A separately approved recovery
must reuse the exact existing artifact version, with **no new upload**, a new
CREATE change-set name and all gates false. No IAM change or retry is performed
by this local correction. Historical preparation text below is not current AWS
state evidence or approval to repeat writes.

**Preparation only. No AWS writes or deployment were performed.** The authorised
21B.3B and 21B.3B.1 read-only identity/preflight checks ran; see [verified findings and IAM
proposals](data_collection_preflight.md). Every future command marked **WRITE**
requires new owner approval. Infrastructure approval is not live-feed approval.
Do not execute the upload/change-set/invoke instructions during preflight.

See [architecture and costs](data_collection_aws.md). Use a single active Sydney
collector/coordinator per provider key. Do not change passenger assistant code.

Start with the [21B.3C.1 owner setup guide](data_collection_owner_setup.md) for
ordered manual IAM/bucket bootstrap, the complete account-specific JSON appendix
and the approval-gated next-command text. It reuses this runbook and changes no
runtime/infrastructure definitions. No AWS bootstrap action has been performed.

## Current decision: shared-concurrency compatibility GO; owner prerequisites remain

21B.3B.1 verified quota **10**, unreserved **10**, functions **0**, with profile
`hopwise` in Sydney, account `<owner-account>`. The 21B.3B.2 template now **omits**
ReservedConcurrentExecutions for all three functions. It does not set zero.
The previous 104-slot requirement is superseded: **no quota increase or plan
upgrade is required for this correction**. SQS maximum concurrency remains 2;
the DynamoDB lease/slot/rate/stop controls remain unchanged.

Creation is still **NO-GO to execute now** until the following owner prerequisites
are complete; once satisfied this design supports a controlled disabled-stack
deployment. Nothing in this runbook authorises AWS writes.

1. Complete the outstanding role/group/log/alarm/queue name checks, relevant
   service quotas and Free-plan feature review. Specific reads remained denied;
   use authorised owner console access or a separately reviewed read-only grant.
2. Review the new local template and IAM bundle (paths below), bootstrap the four
   unchanged boundaries, narrow CFN execution role, separate planner/operator
   grants and private versioned artifact bucket. The new proposed policies remove
   PutFunctionConcurrency; no IAM change was applied by Codex.
3. Recheck GetAccountSettings and identity. The local checker plans four shared
   slots (two mapping workers, one dispatcher, one sequential synthetic test).
   This is headroom for planned operation, not a four-execution ceiling or
   guaranteed capacity. The saved 10/10 snapshot passes; shared traffic can still
   cause throttling and missing samples. Use the guard in section 4.
4. Separately approve the upload and disabled change-set preparation, inspect
   processed resources/code digest/version/IAM, then separately approve execution.
   Do not use old reserved templates or account-specific IAM bundles.
5. After disabled deployment, complete the owner-accepted isolated synthetic
   Linux smoke gate before configuring live credentials or approving feeds.
   Linux compatibility is still unverified. No live endpoint, live credential
   retrieval or recurring collection is permitted in that test.

For worst cases (including ten duplicate/direct invocations), safety dependencies,
cost/isolation trade-offs and remaining denials see the
[current preflight report](data_collection_preflight.md). Shared concurrency
preserves live-fetch exclusion; it does not preserve the old per-function compute
caps. No extra runtime dependency/resource or passenger change is introduced.

## 1. Prerequisites and owner decisions

Available locally: Python 3.11, uv and AWS CLI v2.43.0. cfn-lint 1.61.0 and
aws-sam-translator 1.118.0 ran in isolated uv tool environments; no project/system
installation was made. Source and locally transformed templates both lint with
zero findings. SAM CLI, Docker and a usable WSL/Linux runtime are absent. Do not
claim Linux execution from ELF/wheel inspection. If installing tools later, use
explicit owner action and the official
[SAM](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html),
[cfn-lint](https://github.com/aws-cloudformation/cfn-lint) and
[AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html)
instructions. No install is hidden in a build script.

Authenticate as a non-root owner/deployment role with MFA and short-lived sessions.
Use an existing federated profile, or an owner-created IAM principal/assumable role
with MFA if federation is unavailable. Keep credential setup in AWS's console/
credential manager, outside this repo. No Organizations, Control Tower, automatic
Paid-plan conversion or root access keys are required. Account-management console
checks, quota changes or billing controls remain owner tasks.

Verify in the owner console: Free-plan expiry/remaining credits; availability of
CloudFormation/SAM, Lambda, Scheduler, SQS, DynamoDB, S3, SSM/KMS and CloudWatch in
Sydney; billing alerts and notification delivery; shared Lambda headroom.
No reserved concurrency is requested, so the 100-unreserved reservation floor
does not apply. Do not reintroduce a reservation (including zero), add another
collector/coordinator for the same key or remove the persistent safety gates.
Account-level memory/other feature restrictions still require owner verification.

The [Free-plan rules](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html)
limit duration to six months or exhausted credits and provide selected services.
The public [Free Tier catalogue](https://aws.amazon.com/free/) confirms S3/DynamoDB;
Lambda, SQS, Scheduler and CloudWatch publish ongoing allowances, and Standard
SSM is offered without additional parameter charges. This supports the design,
not proof of a particular account's feature entitlement. There is no complete
account-specific public entitlement matrix. Verify it before creating resources.
No required feature intentionally uses a premium-only offering. Credits/budgets
are not a reliable long-term spending cap. Protect archive access before plan expiry.

### Permissions separation

Runtime roles are defined in `infra/bronze/template.json`:

- Dispatcher: named queue SendMessage and its log stream writes only. IAM's
  `sqs:SendMessage` covers SendMessageBatch; there is no SendMessageBatch IAM action.
- Worker: named queue consume, named table Get/Put/Update (also checked for each
  transaction item), one SSM parameter, KMS decrypt via SSM for that exact parameter
  and `alias/aws/ssm`, Bronze Get/Put prefixes and its logs. No deletes or admin.
- Synthetic: logs only; no S3/SSM/SQS/DynamoDB permissions.
- Scheduler: assume-role trust scoped to the account and **schedule group ARN**;
  invoke only dispatcher. A schedule ARN in that trust condition would be wrong.

The [proposed IAM bundle](../infra/bronze/iam/) separates the developer planner,
owner executor/operator and narrow CloudFormation execution role. Four
owner-managed runtime boundaries must exist before the stack. All runtime roles
have exact names and are retained, preventing CFN cleanup from needing boundary
removal rights. **CAPABILITY_NAMED_IAM** is required. Review the
[manual owner setup and wildcard limitations](data_collection_preflight.md#proposed-permissions-and-manual-owner-setup)
before further grants. The preflight reader is owner-reported attached; deployment
and runtime policy grants remain owner prerequisites. No effective IAM deployment
permission validation is claimed.

## 2. Offline local preparation

From the repository root, build into a **new** directory each time:

```powershell
uv run --offline --frozen python -m data_collection.deployment.build --architecture x86_64 --output build/bronze/my-x86-build
uv run --offline --frozen python -m data_collection.deployment.build --architecture arm64 --output build/bronze/my-arm-build
uv run --offline --frozen python -m data_collection.deployment.validate
uv run --offline --frozen pytest -q tests/test_data_collection_deployment.py tests/test_data_collection_cloud.py
```

After a clean checkout without cached wheels, explicitly add `--download` to the
build command. That permits only public PyPI dependency downloads, installs into
a temporary build target (never the project venv), requires hashes and prebuilt
manylinux2014/Python 3.11 wheels, and retains TLS verification. No source-package
builds, private index or AWS calls are part of packaging. The root `uv.lock` and
passenger dependencies are unchanged.

`infra/bronze/requirements.lock` pins all 20 transitive packages, including boto3
and botocore 1.44.16. Updating it is an explicit review action:

```powershell
uv pip compile infra/bronze/requirements.in --python-version 3.11 --python-platform x86_64-manylinux2014 --generate-hashes --only-binary :all: --no-sources --no-config --native-tls --default-index https://pypi.org/simple --output-file infra/bronze/requirements.lock
```

The ZIP includes an explicit collector source allowlist and locked dependencies.
Botocore retains only S3, DynamoDB, SSM and SQS models plus shared data. It excludes
host launchers, installer paths/RECORD files, caches, `.env`, local data, static
archives, OpenAI, Streamlit and unrelated application code. Source line endings,
ZIP timestamps/order/permissions are normalized. `build.json` records each member
hash, lock hash, binary tags, uncompressed/compressed size and final ZIP hash.
Generated `template.json` locks all three functions to the built architecture and
points at its adjacent `collector.zip`. Never pair an ARM template with an x86 ZIP.

Rebuild verification: two independent x86 builds produced the same SHA-256.
Both architectures have Linux-compatible ELF/wheel tags. Linux/Lambda execution and real permissions still require later checks. Formal
source and transformed schema validation passed in 21B.3B.

Repeat local formal validation in the explicitly isolated tool environment:

```powershell
$env:AWS_EC2_METADATA_DISABLED = 'true'
# First use may need public tool downloads; add --native-tls if needed.
uv tool run --offline --from cfn-lint==1.61.0 cfn-lint --regions ap-southeast-2 --template infra/bronze/template.json
```

No authenticated CloudFormation validate-template request is needed. The bundled
validator is targeted safety lint, not a substitute for formal schema validation
or effective IAM checks. Formal transform/lint evidence from this increment is
ignored under `build/bronze/preflight21b3b/`.

### Prepare the static upload plan (offline)

```powershell
uv run --offline --frozen python -m data_collection.deployment.static --mapping data_collection/local_data/gtfs/static_4166e0caaf5e/pilot.reviewed.json --provenance data_collection/local_data/gtfs/static_4166e0caaf5e/pilot.reviewed.provenance.json --archive data_collection/local_data/gtfs/gtfs.zip --metro data_collection/local_data/gtfs/static_4166e0caaf5e/metro_google_transit.zip --output data_collection/local_data/gtfs/my-static-deployment-plan
```

Use a new output directory. This hashes original national/Metro archives, verifies
existing explicit reviewed routes/fingerprint, preserves original mapping/provenance
and emits a small registry with calendar coverage/version/checksums. It does not
approve a candidate, modify sources or upload. Missing download/version values
remain null. `upload-plan.json` lists five objects, byte counts, original hashes,
base64 checksums and exact content-addressed S3 keys. Local paths stay ignored.
The registry hash is the worker's `StaticManifestSha256`, not its wrapper manifest.

## 3. Account preflight - READ ONLY

These checks were repeated with profile `hopwise` in Sydney after the owner
attached the approved reader. Identity and the concurrent-execution quota now
succeed; the saved quota is 10. This increment makes no new account calls. Remaining specific denials and name checks are in
the preflight report. Do not attach the reader again. Keep x86 architecture,
three disabled gates and resource identifiers unchanged.

```powershell
$PlannerProfile = 'hopwise'
$OwnerProfile = 'hopwise-owner'  # Future separate non-root owner profile, not configured here.
$Region = 'ap-southeast-2'
$Stack = 'hopwise-bronze-research'
$Build = 'build/bronze/preflight21b3b2/x86_64'
$PolicyDir = 'build/bronze/preflight21b3b2/iam-review'
$PlanDir = 'data_collection/local_data/gtfs/deployment_21b3a'
$Setup = Get-Content -Raw "$PolicyDir/setup.json" | ConvertFrom-Json
$ArtifactBucket = $Setup.artifact_bucket
$DeploymentRoleArn = $Setup.execution_role_arn
$env:AWS_MAX_ATTEMPTS = '1'
$env:AWS_RETRY_MODE = 'standard'
# If required by this machine's TLS trust, use only the reviewed public CA export:
# $env:AWS_CA_BUNDLE = (Resolve-Path build/bronze/preflight21b3b/windows-trust.pem).Path
aws sts get-caller-identity --profile $PlannerProfile --region $Region
aws configure get region --profile $PlannerProfile
aws lambda get-account-settings --profile $PlannerProfile --region $Region
aws service-quotas get-service-quota --service-code lambda --quota-code L-B99A9384 --profile $PlannerProfile --region $Region
aws cloudformation describe-stacks --stack-name $Stack --profile $PlannerProfile --region $Region
aws lambda get-function-configuration --function-name hopwise-research-worker --query '{Name:FunctionName,Runtime:Runtime,Architectures:Architectures,State:State}' --profile $PlannerProfile --region $Region
aws dynamodb describe-table --table-name hopwise-research-coordination --profile $PlannerProfile --region $Region
aws sqs get-queue-url --queue-name hopwise-research-slots --profile $PlannerProfile --region $Region
aws s3api head-bucket --bucket $Setup.bronze_bucket --profile $PlannerProfile --region $Region
aws scheduler get-schedule --name hopwise-research-minute --group-name hopwise-research-collection --profile $PlannerProfile --region $Region
```

Verify the expected non-root identity/account locally. Stop on mismatch. Read denials
are not permission to switch credentials, print credentials or enable CLI debug.
Confirm all companion resource names and account feature availability in the owner
console. The code artifact bucket must be separately owner-created with private
access, AES256, versioning and the proposed immutable/TLS bucket policy. The
application stack does not bootstrap IAM boundaries, its CFN role or that bucket.

Offline policy regeneration, if needed (use a new directory):

```powershell
uv run --offline --frozen python -m data_collection.deployment.iam --identity-file build/bronze/preflight21b3b/identity.private.json --output build/bronze/my-owner-review
```

Create local non-secret parameters and CLI JSON with UTF-8 **without BOM**:

```powershell
function Write-LocalJson($Path, $Value) {
    [IO.File]::WriteAllText([IO.Path]::GetFullPath($Path), ($Value | ConvertTo-Json -Depth 20), [Text.UTF8Encoding]::new($false))
}
$StaticPlan = Get-Content -Raw "$PlanDir/upload-plan.json" | ConvertFrom-Json
$Params = @{
    ResourcePrefix = 'hopwise'; EnvironmentName = 'research'
    KeyParameterName = '/hopwise/research/gtfs-rt-key'
    StaticFeedId = $StaticPlan.parameters.StaticFeedId
    MappingSha256 = $StaticPlan.parameters.MappingSha256
    StaticManifestSha256 = $StaticPlan.parameters.StaticManifestSha256
    WorkerMemory = 256; WorkerTimeout = 20
    CollectionEnabled = 'false'; QueueEnabled = 'false'; ScheduleEnabled = 'false'
}
Write-LocalJson "$Build/parameters.json" $Params
uv run --offline --frozen python -m data_collection.deployment.validate --template "$Build/template.json" --parameters "$Build/parameters.json"
$CfnParams = @($Params.GetEnumerator() | ForEach-Object { @{ParameterKey=$_.Key; ParameterValue=[string]$_.Value} })
Write-LocalJson "$Build/cfn-parameters.json" $CfnParams
```

## 4. Immutable upload, change set, disabled stack - WRITE, new approval required

After the owner completes remaining checks and approves the proposed writes,
recheck shared capacity with this **READ-ONLY + local** guard first:

```powershell
$Settings = aws lambda get-account-settings --profile $PlannerProfile --region $Region | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or $null -eq $Settings.AccountLimit) {
    throw 'Unable to verify shared-concurrency headroom; stop.'
}
Write-LocalJson "$Build/account-settings.json" $Settings
uv run --offline --frozen python -m data_collection.deployment.validate --template "$Build/template.json" --account-settings "$Build/account-settings.json"
if ($LASTEXITCODE -ne 0) { throw 'Shared-concurrency/template preflight failed; stop.' }
```

The checker requires four available shared slots for the planned two-worker /
one-dispatcher / one-synthetic footprint. Quota10/unreserved10 passes; this does
not reserve those slots, cap direct invokes or guarantee their availability later.
No quota increase request belongs to this workflow.

Do not use `sam package` for this workflow: the artifact prefix requires conditional
creation and the approved template must pin the returned object version. Verify the
fresh build and upload **one ZIP**, with its checksum, without overwriting:

```powershell
$Manifest = Get-Content -Raw "$Build/build.json" | ConvertFrom-Json
if ($Manifest.architecture -ne 'x86_64') { throw 'Initial deployment must be x86_64.' }
foreach ($File in @(@{Name='collector.zip'; Hash=$Manifest.artifact_sha256}, @{Name='template.json'; Hash=$Manifest.template_sha256})) {
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath "$Build/$($File.Name)").Hash.ToLowerInvariant() -ne $File.Hash) {
        throw 'Build changed; stop and review.'
    }
}
$CodeKey = "hopwise/bronze/sha256/$($Manifest.artifact_sha256).zip"
$Hasher = [Security.Cryptography.SHA256]::Create()
try { $CodeChecksum = [Convert]::ToBase64String($Hasher.ComputeHash([IO.File]::ReadAllBytes((Resolve-Path "$Build/collector.zip")))) }
finally { $Hasher.Dispose() }
$Upload = aws s3api put-object --bucket $ArtifactBucket --key $CodeKey --body "$Build/collector.zip" --if-none-match '*' --server-side-encryption AES256 --checksum-sha256 $CodeChecksum --profile $PlannerProfile --region $Region | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or -not $Upload.VersionId -or $Upload.VersionId -eq 'null' -or $Upload.ChecksumSHA256 -ne $CodeChecksum) { throw 'Versioned upload not confirmed; stop.' }
aws s3api head-object --bucket $ArtifactBucket --key $CodeKey --version-id $Upload.VersionId --checksum-mode ENABLED --query '{Bytes:ContentLength,Checksum:ChecksumSHA256,Version:VersionId}' --profile $PlannerProfile --region $Region
# Compare bytes/checksum/version with the manifest and upload before proceeding.
uv run --offline --frozen python -m data_collection.deployment.publish_plan --build-dir $Build --artifact-bucket $ArtifactBucket --artifact-version $Upload.VersionId --output "$Build/published-template.json"
if ($LASTEXITCODE -ne 0) { throw 'Local version-pinning failed.' }
uv run --offline --frozen python -m data_collection.deployment.validate --template "$Build/published-template.json" --parameters "$Build/parameters.json"
if ($LASTEXITCODE -ne 0) { throw 'Safety validation failed.' }
```

On 412/conflict, stop. Read the existing object's current version/checksum/bytes;
reuse only if the owner verifies it is precisely this immutable artifact. Never
remove the conditional requirement or overwrite. The pinning helper verifies local
ZIP/template checksums again and writes a new local file only; it contacts no AWS
service. Never use an unversioned CodeUri or mix the old/new template manifests.

**WRITE - planner prepares a change set, does not execute it:**

```powershell
$ChangeSet = 'bronze-initial-disabled-' + [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ')
aws cloudformation create-change-set --stack-name $Stack --change-set-name $ChangeSet --change-set-type CREATE --template-body "file://$Build/published-template.json" --parameters "file://$Build/cfn-parameters.json" --capabilities CAPABILITY_NAMED_IAM CAPABILITY_AUTO_EXPAND --role-arn $DeploymentRoleArn --profile $PlannerProfile --region $Region
if ($LASTEXITCODE -ne 0) { throw 'Change-set creation failed; inspect, do not execute.' }
```

**READ ONLY - after change-set preparation completes:**

```powershell
aws cloudformation describe-change-set --stack-name $Stack --change-set-name $ChangeSet --profile $PlannerProfile --region $Region
aws cloudformation get-template --stack-name $Stack --change-set-name $ChangeSet --template-stage Processed --profile $PlannerProfile --region $Region
```

Owner reviews all 23 resources, transformed functions, exact IAM roles/boundaries,
code SHA/object version, disabled gates, absence of custom resources, private
retained/versioned S3, retained/protected table, no TTL/history expiry, encrypted
queues, no NAT/CMK/provisioned capacity, 20s worker timeout, 120s visibility, batch1,
mapping concurrency2, absent function reservations and two alarms. DynamoDB SSEEnabled=false means always-encrypted
AWS-owned-key encryption, not plaintext. Lambda JSON/INFO preserves telemetry.
No creation until shared headroom and the remaining owner prerequisites
are verified. Linux deferral to the later isolated synthetic smoke is accepted;
this is not yet proof of Linux compatibility.

**WRITE - separate owner approval of the concrete change set and identity:**

```powershell
aws sts get-caller-identity --profile $OwnerProfile --region $Region
# Verify separate approved non-root identity; never substitute this profile silently.
aws cloudformation execute-change-set --stack-name $Stack --change-set-name $ChangeSet --profile $OwnerProfile --region $Region
```

**READ ONLY - inspect completion and disabled state:**

```powershell
aws cloudformation describe-stack-events --stack-name $Stack --profile $OwnerProfile --region $Region
$Outputs = (aws cloudformation describe-stacks --stack-name $Stack --query 'Stacks[0].Outputs' --profile $OwnerProfile --region $Region | ConvertFrom-Json)
function Get-Output($Name) { ($Outputs | Where-Object OutputKey -eq $Name).OutputValue }
$Bucket = Get-Output 'BronzeBucket'; $Table = Get-Output 'CoordinationTable'
$Worker = Get-Output 'WorkerFunction'; $Dispatcher = Get-Output 'DispatcherFunction'
$Synthetic = Get-Output 'SyntheticFunction'; $MappingId = Get-Output 'QueueMappingId'
$ScheduleName = Get-Output 'ScheduleName'; $ScheduleGroup = Get-Output 'ScheduleGroup'
$Profile = $OwnerProfile  # Remaining owner operations, not the planner profile.
aws lambda get-function-configuration --function-name $Worker --query '{Runtime:Runtime,Architecture:Architectures,Timeout:Timeout,Memory:MemorySize,Enabled:Environment.Variables.BRONZE_ENABLED}' --profile $Profile --region $Region
foreach ($Function in @($Worker, $Dispatcher, $Synthetic)) {
    aws lambda get-function-concurrency --function-name $Function --profile $Profile --region $Region
    # Expect no ReservedConcurrentExecutions key, not a zero value.
}
aws lambda get-event-source-mapping --uuid $MappingId --query '{State:State,BatchSize:BatchSize,MaximumConcurrency:ScalingConfig.MaximumConcurrency}' --profile $Profile --region $Region
aws scheduler get-schedule --name $ScheduleName --group-name $ScheduleGroup --query '{State:State,Retry:Target.RetryPolicy,Start:StartDate,End:EndDate}' --profile $Profile --region $Region
Write-LocalJson "$Build/control-key.json" @{pk=@{S='control'}}
aws dynamodb get-item --table-name $Table --key "file://$Build/control-key.json" --consistent-read --profile $Profile --region $Region
```

Expect worker BRONZE_ENABLED=false, mapping Disabled, schedule DISABLED and no
control item (or an explicitly owner-created disabled item). Check dispatcher
BRONZE_ENABLED=false too. Do not print all function environment variables. If a
read is denied or any state differs, stop before key configuration/invocations.
No stack creation initializes a key or makes any GTFS request.

## 5. Configure key and static data — ONLINE, approval required

For the initial deployment, **skip to the isolated synthetic test in section 6
first**, then return here only after the Linux validation gate passes and this
setup is separately approved. The synthetic test needs neither the live GTFS key
nor uploaded static archives. Section numbers group the operations; they are not
permission to configure a live key before the accepted isolated smoke test.

Use the **SSM console** to create `/hopwise/research/gtfs-rt-key` as **Standard
SecureString**, default AWS-managed `alias/aws/ssm`, standard throughput. Enter the
key only in that protected console field. Do not put it in a template, parameter
JSON, shell command, transcript, environment dump or screenshot. Do not retrieve
its decrypted value to verify setup. A future owner can inspect non-secret
metadata such as parameter name/type/tier without `--with-decryption`.

Before uploads, compare the local plan/source hashes again. Upload each exact
original file with conditional creation and its SHA-256, then verify server-stored
checksum/size. This is a **five-object bounded upload**, not feed collection:

```powershell
foreach ($Entry in $StaticPlan.objects) {
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $Entry.local_path).Hash.ToLowerInvariant() -ne $Entry.sha256) {
        throw 'Static source changed; regenerate and review the plan.'
    }
    aws s3api put-object --bucket $Bucket --key $Entry.key --body $Entry.local_path --if-none-match '*' --server-side-encryption AES256 --checksum-sha256 $Entry.checksum_base64 --profile $Profile --region $Region
    if ($LASTEXITCODE -ne 0) { throw 'Static upload not confirmed; stop and inspect without overwriting.' }
    aws s3api head-object --bucket $Bucket --key $Entry.key --checksum-mode ENABLED --query '{Bytes:ContentLength,Checksum:ChecksumSHA256}' --profile $Profile --region $Region
    if ($LASTEXITCODE -ne 0) { throw 'Static verification unavailable; stop.' }
}
```

Compare HEAD bytes/checksum with **every** plan entry before enablement. A 412 may
mean an earlier upload exists; stop, verify its checksum/size and only then resume
remaining objects. Do not overwrite or weaken the bucket conditional policy to
resolve a conflict. A successful checksum-addressed registry PUT alone does not
prove all referenced source objects exist. No archive is bundled in Lambda.

Initialize stop state conditionally, never overwriting previous live state:

```powershell
aws dynamodb put-item --table-name $Table --item file://infra/bronze/events/control-disabled.json --condition-expression 'attribute_not_exists(pk)' --profile $Profile --region $Region
```

If it already exists, inspect the current non-secret control state. Do not replace
it or delete slot/receipt history. Missing state already means stopped in code.

## 6. Stage 1 — synthetic cloud smoke (ONLINE, own approval required)

The owner accepted this post-deployment Linux validation gate in 21B.3B.1. Actual
deployment and test invocation still require their deliberate owner approval;
none is executed during preflight. Keep all collection gates false, the mapping
and Scheduler disabled, and persistent control absent/disabled. Do not configure
or retrieve the live GTFS key for this test. The synthetic role has log writes
only, with no SSM/feed-storage/queue/coordination grants. Invoke the dedicated
**logs-only synthetic function** once per chosen memory configuration,
sequentially; no HTTP/SDK path exists in its handler. For a first invocation:

```powershell
aws lambda invoke --function-name $Synthetic --invocation-type RequestResponse --cli-binary-format raw-in-base64-out --payload fileb://infra/bronze/events/synthetic.json "$Build/synthetic-result.json" --profile $Profile --region $Region
```

Expect status `success`, `mode=synthetic-only`, `provider_requests=0`, and two feeds
with 200 synthetic entities each. Inspect Lambda REPORT/platform logs for billed
duration, Init Duration/cold starts and Max Memory Used. Compare 128/256/512 MiB by
reviewing a stack UPDATE change set with **only WorkerMemory changed**; all gates
remain false. Maximum planned smoke invocations: **six** (cold + warm at each of
three memory sizes), sequentially, no automatic loop or retries. Exact supported
cold-start control and Linux import behaviour remain to be verified there.

The existing payload smoke alone does not import/exercise every real handler or
SDK client. Before declaring the Linux gate passed, include an owner-reviewed
isolated import/configuration probe for boto3/Pydantic, dispatcher/worker modules,
disabled handler calls and missing-configuration handling, with HTTP/SDK services
blocked or mocked and the same logs-only role. Preparing that probe is a later
synthetic-test task; no runtime/handler change was made in this preflight.

This validates packaging and raw processing, not queue permissions, static
matching, real data quality or live performance. An optional Docker/SAM local test
must run with network disabled and no mounted credentials; the synthetic handler
needs none. Do not substitute `worker_handler` with real configuration for this test.

## 7. Stage 2 — one live cycle (separate approval, max two GTFS requests)

Only after stage 1, static/key checks and owner approval:

1. Review a stack UPDATE change set with `CollectionEnabled=true`, but
   `QueueEnabled=false`, `ScheduleEnabled=false`. No background producer/consumer.
2. Explicitly enable the existing control item (do not delete it):

```powershell
Write-LocalJson "$Build/control-key.json" @{pk=@{S='control'}}
Write-LocalJson "$Build/control-on.json" @{':on'=@{BOOL=$true}; ':zero'=@{N='0'}}
aws dynamodb update-item --table-name $Table --key "file://$Build/control-key.json" --update-expression 'SET enabled=:on, failed_cycles=:zero' --expression-attribute-values "file://$Build/control-on.json" --condition-expression 'attribute_exists(pk)' --profile $Profile --region $Region
```

3. Generate a fresh logical-slot SQS envelope locally, invoke the worker **once**,
   synchronously within the freshness window, then stop immediately:

```powershell
$Now = [DateTimeOffset]::UtcNow
$Slot = [long]([Math]::Floor($Now.ToUnixTimeSeconds() / 30) * 30)
$Message = @{schema_version='1.0'; slot=$Slot; due_utc=$Now.ToString('o')} | ConvertTo-Json -Compress
Write-LocalJson "$Build/one-cycle.json" @{Records=@(@{body=$Message})}
aws lambda invoke --function-name $Worker --invocation-type RequestResponse --cli-binary-format raw-in-base64-out --payload "fileb://$Build/one-cycle.json" "$Build/one-cycle-result.json" --profile $Profile --region $Region
Write-LocalJson "$Build/control-off.json" @{':off'=@{BOOL=$false}}
aws dynamodb update-item --table-name $Table --key "file://$Build/control-key.json" --update-expression 'SET enabled=:off' --expression-attribute-values "file://$Build/control-off.json" --profile $Profile --region $Region
```

There is no automatic retry if it fails. This envelope may be rejected if setup
was slow; that is not permission to try again. Inspect safe statuses and ask for
another explicit trial if needed. One invocation exits within 20s; no schedule or
queue consumption is enabled, so interruption cannot create recurring collection.
Turn `CollectionEnabled` false again through a reviewed update after inspection.

Verify two attempts maximum, correct timestamps/checksums, independent manifests,
static identities, no credential logging, stop/failure behaviour and actual data
freshness. A batch acknowledgement is **not proof of successful capture**: inspect
manifests/receipts and the worker's fixed status events.

## 8. Stage 3 — bounded 30-minute trial (design only, new approval required)

No such trial was run or enabled in 21B.3A or 21B.3B. Prepare a **future** UTC minute window:

```powershell
uv run --offline --frozen python -m data_collection.deployment.benchmark --start-utc <approved-future-UTC-minute> --minutes 30 --output build/bronze/my-benchmark-plan.json
```

The planner rejects >30 minutes and emits an end timestamp one second before the
next minute boundary. The cron schedule then has at most **30 distinct minute
slots → 60 collection slots → 120 GTFS HTTP requests**. Prepare a new parameter
file from that plan with all three gates true, validate it with the local validator,
create an **UPDATE** change set using the command pattern in section 4, inspect
its exact start/end and memory settings, and execute only after separate approval.
Initialize/review control first. Use the same table for every scheduled message.

Native Scheduler **EndDate** stops new scheduled work even if the laptop shuts
down. Worker deduplication, request gates, freshness checks, no retries and hard
timeout limit remaining work. The planner reserves an **80-second grace bound**
after EndDate for permitted in-flight/delayed work. Scheduling does not promise
exact 30s timing or all 60 successful cycles. Delivery jitter, overlap protection
or stale messages can create missing slots. No burst catch-up.

The maximum assumes this is the only producer, no manual invokes/sends/redrives,
no window extension and the reviewed minute cron/identity remains intact. It is
not a global request/spending cap against an owner changing configuration.
CloudFormation's rule requires dates; **the offline validator enforces <=30 minutes**.
Bypassing it can create a much longer finite window. These limitations must be
part of the live-trial approval. There is no indefinite default schedule.
Queue polling may remain active after scheduling ends, with small ongoing costs;
turn off the event mapping and control at the end. No further GTFS requests are
created by empty polling.

### Measurements and acceptance criteria

Record both observed values and unmeasured gaps:

| Measurement | Evidence / method |
| --- | --- |
| Handler/billed/init duration, max memory | Native Lambda platform REPORT; use billed duration including cold-start effects for cost |
| Actual interval, missing logical slots, duplicates/stale outcomes | Existing safe worker event + durable slot records; capture times in manifests |
| Feed/vehicle freshness, raw/committed bytes | Existing quality/manifests; header freshness is distinct from measurements |
| Actual SQS delay separate from Scheduler jitter | **Benchmark-only instrumentation still needed** to retain due time + receive/start time; current slot lag alone cannot separate them |
| Exact HTTP/S3/DynamoDB call counts | **Benchmark-only SDK/transport counters or approved service request metrics still needed**; manifest count is not PUT count and DynamoDB consumed units are not request counts |
| Storage growth | Owner snapshot inventory/HEAD and native daily storage metrics; no per-capture LIST in the hot path |
| Log volume | Native CloudWatch IncomingBytes/retention; no automatic extra custom metrics |
| Recovery | Stop, inspect/reconcile prepared receipts; destructive failure injection requires its own approved scope |

Prepare/test that small benchmark-only measurement layer before approving stage 3;
this increment intentionally leaves collector logic unchanged. Do not claim exact
per-operation cloud measurements from protocol estimates. Paid S3 request metrics,
CloudTrail data events, detailed logs or extra alarms would need separate cost review.

Proposed acceptance: zero raw checksum/association failures or credential exposure;
no overlapping provider cycles/repeated slot fetches; <=120 scheduled feed requests;
all attempts accounted as committed, explicit failure, rejected or unresolved gap;
>=90% of intended slots captured (investigate every missing slot); report actual
median/p90/max intervals and longest gap rather than asserting a cadence guarantee;
confirm emergency stop prevents the next unstarted feed and neither job refetches
history. Target peak memory <=80% of allocation with headroom against maximum-size
feeds. Project month-1/6/12 **gross** cost from actual billed duration/request/log
counts; require <USD10 with headroom, aim for <=USD5. Do not weaken quality or
silently reduce the approved 30s/24h target to make the estimate pass.

Use real captures only as predictions/status/GPS evidence, not observed station
arrivals or occupancy labels. A single 30-minute cloud test cannot establish
long-term source stability, all-day volume or modelling suitability.

## 9. Emergency shutdown, recovery and rollback — ONLINE, approval required

First stop provider work via the persistent gate, then stop delivery and polling:

```powershell
Write-LocalJson "$Build/control-key.json" @{pk=@{S='control'}}
Write-LocalJson "$Build/control-off.json" @{':off'=@{BOOL=$false}}
aws dynamodb update-item --table-name $Table --key "file://$Build/control-key.json" --update-expression 'SET enabled=:off' --expression-attribute-values "file://$Build/control-off.json" --profile $Profile --region $Region
aws lambda update-event-source-mapping --uuid $MappingId --no-enabled --profile $Profile --region $Region
```

Disable Scheduler while preserving its full target/retry/time configuration:

```powershell
$Schedule = aws scheduler get-schedule --name $ScheduleName --group-name $ScheduleGroup --profile $Profile --region $Region | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw 'Use the console to disable the schedule; persistent stop remains active.' }
$Disabled = @{}
foreach ($Name in @('Name','GroupName','Description','ScheduleExpression','ScheduleExpressionTimezone','FlexibleTimeWindow','StartDate','EndDate','Target','KmsKeyArn')) {
    if ($null -ne $Schedule.$Name) { $Disabled[$Name] = $Schedule.$Name }
}
$Disabled['State'] = 'DISABLED'
Write-LocalJson "$Build/schedule-disabled.json" $Disabled
aws scheduler update-schedule --cli-input-json "file://$Build/schedule-disabled.json" --profile $Profile --region $Region
```

Do not assume a partial UpdateSchedule request preserves omitted fields. Record
failures without retry loops; use authorised console access if needed. Independently
verify persistent enabled=false, mapping Disabled and Scheduler DISABLED. Mapping
disablement is asynchronous; in-flight invocations may finish. Stop does not recall
an HTTP request already authorised/in flight, but the next feed must recheck the
persistent gate. Allow up to the 20s hard timeout to drain existing workers and
40s for an unreleased lease to expire. Preserve all claims, receipts, rate fields
and partial captures; do not clear history or bulk-redrive stale queue entries.

Then return the stack's three gates to false through a reviewed UPDATE change set.
Manual mapping/Scheduler changes create deliberate emergency drift; record and
reconcile it before resuming. No shutdown or restart step uses PutFunctionConcurrency,
sets a reservation to zero or restores one. If the persistent stop write is denied
or fails, disabling both delivery controls is still useful but does not revoke
already authorised HTTP; verify/repair stop using owner access before recovery.
Never leave a second environment running with the same provider key.

### Recover incomplete captures without new GTFS calls

Keep collection stopped. Read specific slot/feed receipts by key, not by deleting
or reclaiming the slot. The existing `DynamoCoordinator.receipts(slot)` and
`S3BronzeStore.reconcile(receipts)` are the implementation interfaces. A recovery
operator needs only scoped DynamoDB GetItem and S3 Get/conditional Put; it needs
no SSM key or feed/network access. Use a separately approved Python environment
with the pinned SDK if running that API locally; it is not installed in the
passenger environment by this task.

A CLI-assisted recovery can inspect and download a specific receipt/raw object:

```powershell
$SlotEpoch = <observed-incomplete-slot-epoch>
Write-LocalJson "$Build/receipt-key.json" @{pk=@{S="slot#$SlotEpoch#trip_updates"}}
aws dynamodb get-item --table-name $Table --key "file://$Build/receipt-key.json" --consistent-read --profile $Profile --region $Region
```

Persist the exact receipt string locally as UTF-8 without BOM; inspect its raw key,
manifest key, original hash and lengths. Download that raw key with `aws s3api
get-object`, verify bounded gzip decompression and SHA-256 using the existing
adapter, then conditionally write the **same** prepared manifest. Prefer the
existing `reconcile` method over hand-editing metadata. It returns `committed`,
`response_not_durable`, or `unrecoverable_or_storage_unavailable`; do not label a
missing raw response recovered. Reconciliation never fetches the provider. Leave
orphaned valid raw objects intact; do not delete research bytes as cleanup.

### Rollback

Keep the previous ZIP, build manifest/hash, packaged template and parameter files.
Stop the collector first. Prepare/review an UPDATE change set using the known-good
packaged template, all collection gates false, and the same data resource names.
Reject unexpected replacements. Recover storage receipts before resuming. Changing
memory/timeouts must stay within the template's 10/15/20s timeout choices and
128/256/512 MiB memory choices; raising timeout beyond 20s violates lease safety.

If the first stack creation fails, Retain policies may leave resources behind.
Review/import retained resources or choose a new disabled environment explicitly;
do not delete a bucket/table or overwrite history to fix a naming conflict.

### Safe stack cleanup

After owner approval, stop all gates/delivery first and inspect resources:

```powershell
aws cloudformation list-stack-resources --stack-name $Stack --profile $Profile --region $Region
aws cloudformation delete-stack --stack-name $Stack --profile $Profile --region $Region
```

S3/bucket policy, DynamoDB and queues/log groups have Retain and UpdateReplacePolicy
protections. No bucket-emptying or DynamoDB deletion is part of cleanup. Retained
data continues to incur storage charges; document its owner/access and archive plan.
The two native alarms, mappings, functions and schedules can be removed.
The four boundary-protected runtime roles are retained too; separate owner-only
cleanup of retired roles must follow function removal, using the reviewed
owner-role-cleanup policy. CFN cannot remove their boundaries or delete them. Log retention and SQS operational-message expiry are bounded operational
policies, not automatic deletion of raw research data or static provenance.

## 10. Cost review and release gates

The template matches the earlier approximately **$5.30 gross / $3.29 with available
ongoing allowances** initial-month model at 256 MiB/3s, not guaranteed AWS costs.
The optional synthetic function and its log group have no execution cost while
idle; six planned smoke invocations are an extra bounded test expense. The old reservations had no reservation fee, so removing them does not
reduce baseline compute cost. Shared concurrency is not provisioned concurrency. Artifact
ZIP storage/upload, static upload/verification, code versions, JSON log overhead
and any later benchmark instrumentation add small but real costs. Two alarms are
already in the model. SNS is an optional existing topic reference, not a new stack.

DynamoDB uses its default AWS-owned encryption key rather than a managed DynamoDB
KMS key to avoid an unmodeled per-key-operation charge. No NAT, VPC endpoints, CMK,
provisioned pollers/concurrency, custom metrics, recurring reconciler or scheduled
static downloader is added. Empty queue polling can cost money after scheduling
stops; disable the mapping. Retained S3/table history continues growing. Measure
real billed duration (including initialization where billed), request units and
log bytes before approving unattended use. A low handler-only duration is not a
complete cost measurement. Gross $5 remains a preference; $10 is a planning ceiling,
not an AWS enforcement guarantee. Do not rely on credits or choose a Paid plan
without a separate owner decision.

Source/transformed/built formal validation is complete. Shared-quota compatibility
is GO for the recorded 10/10 account snapshot, with no increase or plan upgrade.
Immediate creation is still NO-GO until remaining owner name/feature checks,
IAM/artifact bootstrap and concrete change-set/code-version approval are complete.
Linux deferral is accepted, but compatibility is unverified until the isolated
post-deployment synthetic test passes. Key/static setup and live collection need
separate approvals. Stage3 needs the missing benchmark-only timing/counters and
an exact finite-window/cap approval. No unattended approval is implied.

Shared capacity removes per-function isolation. Extra duplicate/direct invocations,
SDK calls on rejected claims, throttling/redelivery and logs can increase cost or
lose samples; neither concurrent slots nor session controls cap total spending.
The USD5 target/USD10 planning ceiling and previous base estimate are unchanged.
Keep synthetic invokes sequential and collection off, restrict private invoke
permissions, monitor captures versus invocations and measure billed usage before
unattended approval. New source/IAM proposals and acceptance results are in
[the 21B.3B.2 preflight report](data_collection_preflight.md).

Primary technical references:

- [Python Lambda packaging](https://docs.aws.amazon.com/lambda/latest/dg/python-package.html).
- [Scheduler timing](https://docs.aws.amazon.com/scheduler/latest/UserGuide/schedule-types.html),
  [group-scoped trust](https://docs.aws.amazon.com/scheduler/latest/UserGuide/cross-service-confused-deputy-prevention.html).
- [SQS timers](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-message-timers.html),
  [Lambda SQS settings](https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-configure.html).
- [DynamoDB default encryption](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/EncryptionAtRest.html).
- [Native Lambda log levels](https://docs.aws.amazon.com/lambda/latest/dg/python-logging.html),
  [reserved concurrency](https://docs.aws.amazon.com/lambda/latest/dg/configuration-concurrency.html),
  [new-account quotas](https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html).
- [CloudFormation retention](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-attribute-deletionpolicy.html).
- [Python runtime lifecycle](https://docs.aws.amazon.com/lambda/latest/dg/lambda-runtimes.html):
  plan a Python 3.11 runtime review before its documented June 2027 deprecation;
  no runtime upgrade was made in this increment.

A fully disabled fresh stack has no scheduled Lambda invocations or SQS polling,
but its two alarms can still cost approximately **$0.20/month gross** even with
alarm actions disabled, plus any retained artifact/data/log storage. Disabling
collection does not erase those charges. Remove alarms only through a separately
reviewed cleanup; no automatic billing shutdown or spending cap is claimed.
