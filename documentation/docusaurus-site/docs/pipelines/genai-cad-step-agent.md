# GenAI CAD STEP Agent Pipeline

The GenAI CAD STEP Agent pipeline creates or modifies a CAD STEP file (`.stp`, `.step`) from a natural-language instruction. A [Strands Agents](https://strandsagents.com) agent reads the instruction, optionally researches the design on the internet, writes CadQuery (Open CASCADE) Python scripts, runs them in a sandbox with a bounded self-repair loop, and writes the resulting STEP file back to the asset together with a report of what was done and what could not be completed. The agent uses an Amazon Bedrock model by default and can be switched per run to an OpenAI model when the deployment configures an API-key secret.

## Modes and Templates

The pipeline ships two templates over one pipeline, and a workflow for each:

| Template                  | Workflow                        | Input                        | Result                                                                                                                                                    |
| :------------------------ | :------------------------------ | :--------------------------- | :-------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `cad-step-agent-modify`   | GenAI CAD STEP Agent - Modify   | Exactly one `.stp` / `.step` | The changed part, written to the input file's own path and name (a new version of that file) unless a prefix or file name override is set.                |
| `cad-step-agent-generate` | GenAI CAD STEP Agent - Generate | None                         | A brand-new STEP file on the output asset chosen at execution time; its name comes from the design name or the prompt plus a timestamp unless overridden. |

The modify workflow carries a disarmed file-upload trigger for `*.stp` and `*.step` files (`autoRegisterAutoTriggerOnFileUpload` arms it). The generate workflow has no trigger; the output asset is selected when the workflow is executed.

## Template Tags

Every tag has a default, so both workflows run with no arguments; the defaults produce a geometry report of the input (modify) or a sample mounting plate (generate).

| Tag                       | Type                     | Default     | Purpose                                                                                                                                                                                                                       |
| :------------------------ | :----------------------- | :---------- | :---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `PROMPT`                  | string                   | (see above) | The design instruction: the change to make to the input file, or the part to create.                                                                                                                                          |
| `OUTPUT_FILENAME`         | string                   | `""`        | File name override (no folders). Empty keeps the input name (modify) or generates a name (generate). The STEP extension is kept or added.                                                                                     |
| `OUTPUT_FILENAME_PREFIX`  | string                   | `""`        | Prefix prepended to the resolved file name, so a modify run writes a separate file instead of a new version of the input.                                                                                                     |
| `ALLOW_INTERNET_RESEARCH` | boolean                  | `true`      | Registers the web search and page fetch tools for this run, when the deployment allows research (`allowInternetResearch`, off by default). The queries go to third-party search engines; see [Configuration](#configuration). |
| `MODEL_PROVIDER`          | enum `bedrock`, `openai` | `bedrock`   | The model provider for this run. `openai` requires the deployment's `openAi.apiKeySecretArn` and `openAi.modelId`.                                                                                                            |
| `MODEL_ID`                | string                   | `""`        | For `openai`, replaces `openAi.modelId`. For `bedrock`, leave empty: a model other than `bedrockModelId` is refused before the run.                                                                                           |
| `MAX_ATTEMPTS`            | integer                  | `4`         | How many generated-script attempts the agent may make (1-10). Each attempt validates the produced STEP file and feeds the result back to the agent.                                                                           |
| `WRITE_AGENT_METADATA`    | boolean                  | `false`     | Also writes the run's `cadAgent*` file metadata and the `cadAgentStatus` and `cadAgentMode` file attributes on the STEP file. The measured file attributes and the report are written either way.                             |
| `DESIGN_NAME`             | string (generate only)   | `""`        | Short name used for the generated file name, for example `Jetson Nano carrier board` becomes `jetson-nano-carrier-board-<timestamp>.step`.                                                                                    |

### Output file naming

1. An override is sanitized (folders, control characters and leading dots removed).
2. A modify run keeps the input file's extension; a generate run writes `.step` unless the override carries `.stp` or `.step`.
3. The base name is the override, else the input's base name (modify), else a slug of the design name or of the first words of the prompt followed by `-YYYYMMDD-HHMMSS` (generate).
4. The prefix is prepended last, so it stacks on an override.

A name that VAMS does not accept is refused before any compute starts, and the execution is failed with the reason.

## Outputs

Every run that produced a valid STEP file writes these to the asset:

-   **The STEP file**, at the input file's asset-relative path (modify) or the asset root (generate).
-   **A Markdown report** beside it, named `<file>.cad-agent-report.md`: the instruction, each attempt's outcome and the tail of its script output, the final geometry summary (solid count, bounding box, volume, features — all measured on the file's solids; the PMI annotation planes and curves an AP242 export carries are counted, not measured, and are dropped from the output file), the web sources consulted, and every requested element the agent could not complete. When a modify run's input carries such annotation geometry and the output file does not, the pipeline itself says so in a closing line of the summary (in the report, and in `cadAgentSummary` when the agent metadata is written) and gives its face and edge count in the geometry summary: under `dropped_non_solid_geometry` when it was removed from what the script wrote, under `dropped_input_non_solid_geometry` when the script wrote the solids alone.
-   **File metadata** on the STEP file, when the run's `WRITE_AGENT_METADATA` tag is `true`: `cadAgentStatus` (`succeeded` or `partial`), `cadAgentSummary`, `cadAgentUnresolved` (JSON list), `cadAgentSources` (JSON list), `cadAgentModel`, `cadAgentAttempts`, `cadAgentGeometry` (empty when the run has no geometry summary), and `cadAgentRunId`. Every such run writes all eight keys. These are queryable like any other file metadata.
-   **File attributes** on the STEP file: the measured figures as separate values that a search can filter on, listed in the table below. `cadAgentStatus` and `cadAgentMode` are written only when `WRITE_AGENT_METADATA` is `true`; the measured figures are written on every run.

| Attribute                                | Value                    | Meaning                                                                                                    |
| :--------------------------------------- | :----------------------- | :--------------------------------------------------------------------------------------------------------- |
| `cadAgentStatus`                         | `succeeded` or `partial` | The run's outcome (the same value as the `cadAgentStatus` metadata key). With `WRITE_AGENT_METADATA` only. |
| `cadAgentMode`                           | `generate` or `modify`   | The mode the run used. With `WRITE_AGENT_METADATA` only.                                                   |
| `cadVolumeMm3`                           | decimal                  | Volume of the file's solids, in mm³.                                                                       |
| `cadBboxXMm`, `cadBboxYMm`, `cadBboxZMm` | decimal                  | Size of the solids' bounding box along X, Y and Z, in mm.                                                  |
| `cadSolidCount`                          | integer                  | Number of solids in the file.                                                                              |
| `cadHoleCount`                           | integer                  | Number of holes the inspection counted, through and blind.                                                 |
| `cadFilletCount`                         | integer                  | Number of fillet-like faces: convex partial cylinders and every toroidal face.                             |
| `cadUnits`                               | `mm`                     | The unit of the figures above. The inspection measures in millimetres whatever the file declares.          |

VAMS file attributes are string-typed, so each figure is written as a decimal string rounded to three places, for example `59363.827` or `100`. Every run writes every attribute in the table, and a figure the run did not measure is written empty: a run whose feature summary failed writes `cadHoleCount` and `cadFilletCount` as `""`, and `cadUnits` is empty when no figure was measured. Because the attributes are applied as an update to the file's existing values, this is what keeps a new version of a file (a modify run's default output) from carrying a figure an earlier run measured. Concave corner rounds are not counted in `cadFilletCount`; the geometry summary lists them under `partial_round_cuts`.

A run with `WRITE_AGENT_METADATA` on likewise writes all eight `cadAgent*` metadata keys and both status and mode attributes. A run with it off writes none of them, so a file whose earlier run had the tag on keeps that run's `cadAgent*` metadata and its `cadAgentStatus` and `cadAgentMode` attributes; delete those keys from the file's metadata and attributes if they should not remain.

The run also writes two files to the execution's results folder, which the execution's detail page lists under **Output Results** and shows as text:

-   `cad-agent-result.json`: the outcome as one JSON object — `status`, `mode`, `outputFile`, `model`, `runId`, `attempts`, `unresolvedCount`, `summary`, `assumptions` (the items of the summary's "Assumptions:" line), `unresolved`, `checks` (the agent's per-feature checks), `sources` and `geometry` (the measured geometry summary). The lists are bounded the way the file metadata is (at most 25 items and 2000 characters per list), and a geometry summary too large for the row the execution record stores is written as `{"clipped": true}`, so the file always fits that row.
-   `cad-agent-report.md`: the same Markdown report as the one beside the STEP file, so the execution record also carries the instruction and the tail of each attempt's script output (at most 6000 characters per attempt). It is bounded to the row: when the report is too large for it, this copy names the report beside the STEP file in place of its Geometry section, and a copy still too large is cut to the row's size with a closing note. The report beside the STEP file always keeps the full geometry summary.

A run is `partial` when the agent produced a valid STEP file but recorded elements it could not complete or verify — a reference design it could not find online, a stated dimension it could not meet — or completed the work on assumptions about figures the instruction specifies or implies (a named product's hole pattern taken from memory); the report's "Not completed" section and the result's `unresolved` list name each one (and `cadAgentUnresolved`, with `WRITE_AGENT_METADATA` on). A value the instruction leaves open and the agent chose (a wall thickness, a fillet radius) is listed under "Assumptions" in the run's summary and does not by itself make a run `partial`. A run that produces no valid STEP file within its attempt or time budget fails and writes no report; the execution record carries the reason and the attempt count. A modify run whose input file does not load as a solid part — a file the STEP reader refuses, or one that holds no solid — fails before the agent starts, with a reason that begins "The input STEP file could not be read as a solid part". It writes nothing, so the input file gets no new version. The execution's success payload carries the outcome summary only, never the scripts' output; the results-folder copy of the report does carry the output tails, as listed above.

## Architecture

```mermaid
flowchart LR
    A[VAMS workflow] --> B[vamsExecute Lambda]
    B --> C[openPipeline Lambda]
    C --> D[Step Functions]
    D --> E[constructPipeline Lambda]
    E --> F{runtime}
    F -->|agentcore| G[invokeAgentRuntime Lambda] --> H[Amazon Bedrock AgentCore Runtime]
    F -->|fargate| I[executeBatchJob Lambda] --> J[AWS Batch on Fargate]
    H --> K[Strands agent + CadQuery sandbox]
    J --> K
    K --> L[Amazon S3: STEP, report, metadata, attributes, result]
    K --> M[Task token callback]
    M --> N[pipelineEnd Lambda]
```

The `constructPipeline` Lambda validates the run's settings and resolves the output file name before any compute starts. The agent container then downloads the input file (if any) and reads it, failing a modify run whose input does not load as a solid part, builds the agent with the tools the run allows, and runs it under a wall-clock watchdog. On a modify run every script result also states what the attempt changed against the input — volume, hole and solid counts, bounding box — and treats a volume difference within the part's re-export noise band (one millionth of the input's volume, at least 0.001 mm³, stated in the result as `unchanged_below_mm3`) as no change. The outcome is derived from the tools' recorded state — the attempts made, the best validated output, the agent's `finish` call — rather than from the model's prose.

### Runtimes

| Runtime               | Where the agent runs                                                                                                                                                                                                            | Networking                                                                                                                                                  | Warm capacity                                                                                                                                                                                              |
| :-------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | :---------------------------------------------------------------------------------------------------------------------------------------------------------- | :--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `agentcore` (default) | An Amazon Bedrock AgentCore Runtime hosting the container (`linux/arm64`, built by AWS CodeBuild). The invoke Lambda hands the run to the runtime, which acknowledges at once and reports the task token when the run finishes. | The runtime uses public network mode: research reaches the internet directly, and no container runs in the VPC. Commercial partition only.                  | `agentCore.warmSessionSlots` fixed session ids are reused across runs; a session stays alive for `idleRuntimeSessionTimeoutSeconds` (up to `maxLifetimeSeconds`), so repeat runs land on a warm container. |
| `fargate`             | An AWS Batch job on Fargate (`linux/amd64`, 2 vCPU and 16 GiB) in the private pipeline subnets, submitted by the `executeBatchJob` Lambda and registered as abortable.                                                          | Private subnets with NAT egress for research (adds public subnets and one NAT gateway per Availability Zone). Available wherever Amazon Bedrock is offered. | None: each job starts a fresh container.                                                                                                                                                                   |

One container image serves both runtimes; the AWS CodeBuild project builds the platform the selected runtime needs. The deployment waits for that build: the image-build custom resource completes only when CodeBuild has pushed the content-addressed tag, and the AgentCore Runtime (or the Batch job definition) is created after it. A first deploy, and any deploy that changes the container sources, is therefore longer by the build's duration (typically 10-20 minutes). The AgentCore Runtime accepts an image of at most 2048 MB (a fixed service quota); the CadQuery/Open CASCADE dependencies make this image large, so a change that adds dependencies should be checked against that cap (`aws ecr describe-images` reports `imageSizeInBytes`).

An asset whose bucket is in another Region of the deployment's partition is supported on both runtimes: the definition carries each asset bucket's Region from the workflow manifest (`bucketRegions`), and the container reads the input file and writes every output with an Amazon S3 client for that bucket's Region ([External S3 setup](../deployment/external-s3-setup.md#pipelines-and-cross-region-inputs)).

### Logs

Every run registers the pipeline's state machine log group, `/aws/vendedlogs/VAMSStateMachine-CadStepAgent<hash>`, with its execution. Where the container's own output goes depends on the runtime:

| Runtime     | Container log group                                    | In the execution's logs view                                                                                                                                                                                                                                                                                                                                         |
| :---------- | :----------------------------------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `fargate`   | `/aws/vendedlogs/Pipelines/CadStepAgent<hash>`         | Yes: the run registers the Batch job's log stream as a container source.                                                                                                                                                                                                                                                                                             |
| `agentcore` | `/aws/bedrock-agentcore/runtimes/<runtime id>-DEFAULT` | No. Amazon Bedrock AgentCore creates the group and names its streams `<date>/[runtime-logs]<instance id>`, and a warm session serves several runs, so a stream is not one run's. Open the group in Amazon CloudWatch and filter on the `runId` from the run's `cad-agent-result.json`; the container logs it at the start of the run (`agent run start id=<runId>`). |

The `agentcore` group is created by the service rather than the stack, so it carries the service's default encryption and no retention policy, and it remains after the stack is deleted (see [Uninstall](../deployment/uninstall.md)).

## Configuration

Enable the pipeline in `infra/config/config.json`:

```json
{
    "app": {
        "useGlobalVpc": { "enabled": true },
        "pipelines": {
            "useGenAiCadStepAgent": {
                "enabled": true,
                "runtime": "agentcore",
                "useCodeBuild": true,
                "autoRegisterWithVAMS": true,
                "autoRegisterAutoTriggerOnFileUpload": false,
                "bedrockModelId": "global.anthropic.claude-opus-5-5",
                "openAi": { "modelId": "", "apiKeySecretArn": "" },
                "allowInternetResearch": false,
                "bedrockGuardrail": { "guardrailId": "", "guardrailVersion": "" },
                "agentCore": {
                    "warmSessionSlots": 0,
                    "idleRuntimeSessionTimeoutSeconds": 900,
                    "maxLifetimeSeconds": 28800
                },
                "maxRunSeconds": 3600
            }
        }
    }
}
```

Every option is described in the [Configuration Reference](../deployment/configuration-reference.md#genai-cad-step-agent-apppipelinesusegenaicadstepagent). Three points shape a deployment:

-   **Model.** Set `bedrockModelId` to a model available in the deployment's Region whose lifecycle status is `ACTIVE` (the commercial template uses Claude Opus 5.5, `global.anthropic.claude-opus-5-5`, and the GovCloud template `us-gov.anthropic.claude-opus-5-5`; the EU Sovereign Cloud template leaves it empty; a deployment that keeps the default needs Amazon Bedrock access to Claude Opus 5.5). [Choosing an Amazon Bedrock model](../deployment/configuration-reference.md#choosing-an-amazon-bedrock-model) shows how to check a model and which model ids each partition accepts. To offer OpenAI models, store the API key in AWS Secrets Manager (as a plain string or as JSON with an `apiKey` key) and set `openAi.apiKeySecretArn` and `openAi.modelId`; a run then selects it with the `MODEL_PROVIDER` tag. The container role's Amazon Bedrock grant names only `bedrockModelId`, so the `MODEL_ID` tag can override the OpenAI model but not the Bedrock one; to use another Bedrock model, change `bedrockModelId` and redeploy.
-   **Guardrail.** Leave `bedrockGuardrail` empty and the deployment creates an Amazon Bedrock guardrail with a prompt-attack input filter (strength `LOW`) and applies it to every run; or name an existing guardrail's id and numbered version (or `DRAFT`) to apply your own, for example one that adds denied topics or word filters. The guardrail is applied whichever model provider a run uses.
-   **Internet research.** Off by default in every partition. `allowInternetResearch` is the deployment master switch. With it on, a run's `ALLOW_INTERNET_RESEARCH` tag decides; with it off, the search and fetch tools are never registered. Research is not an AWS service: with it on, the agent sends search queries, which the model writes from the run's design prompt, to third-party web search engines through the [`ddgs`](https://pypi.org/project/ddgs/) metasearch library, and fetches the public web pages it picks, over the deployment's NAT gateway (`fargate`) or the AgentCore Runtime's public network (`agentcore`). Turn it on only when sending design details to those engines is acceptable. In the GovCloud and EU Sovereign partitions it is always off: `allowInternetResearch: true` fails synthesis there with a configuration error.

### Warm sessions

`agentCore.warmSessionSlots` trades start-up latency for concurrency. With `0` (the default) every run gets a fresh runtime session and its own container; runs are independent but each pays the container start. With `N` slots, runs are hashed onto `N` fixed session ids that the runtime keeps warm for `idleRuntimeSessionTimeoutSeconds`, so repeat runs start on a warm container — but one session hosts one run at a time: a run that lands on a slot whose session is still busy is refused by the container and retried by the workflow onto the same slot (30 seconds apart, doubling, four times, about 7.5 minutes in all; a run that still finds the slot busy then fails), and a session that reaches `maxLifetimeSeconds` mid-run ends that run. Size the slot count to the expected concurrency, or keep `0` where runs are rare or long.

A warm slot reuses one container, and its file system, for every run that lands on it. Each run starts with no process from an earlier run: the container ends every process of its account other than its init and its server once a run holds the slot and again when the run ends, and the run's working directory is removed when it ends. Keep `warmSessionSlots` at `0`, a fresh container per run, when runs come from users or databases that should not share a container.

## Security Model

-   **Generated scripts run in a bounded subprocess.** Each script runs in its own session with an isolated interpreter (`python -I`), an allow-listed environment (no AWS credential variables, no task token, no model API key), no network access, resource limits (address space, process count, file size), a per-attempt working directory, a wall-clock timeout that kills the whole process group and every process the script left outside it that is still reachable through its parent chain or its session, and a bounded (3 s) wait for the output after that kill, so a process the sandbox could not reach cannot stall the agent — on `fargate` it ends with the job's container, and on `agentcore` with the run (see [Warm sessions](#warm-sessions)), and a stop request that arrives while it holds the output pipe takes effect within the script timeout plus that grace (about 303 s at the default) — and a bounded output tail. Every process above the script that holds the task environment is non-dumpable: the container's init (PID 1, the image's own entrypoint on both runtimes, which forwards stop signals to the agent and reaps orphaned processes) makes itself non-dumpable before it starts the agent, and the agent does the same before it runs a script, so a script that walks the process tree through `/proc` finds no ancestor whose environment, memory or open files it can read; the command lines, which `/proc` shows regardless, carry module names only. Both fail closed: an init that cannot make itself non-dumpable does not start the agent, and an agent that cannot runs no script (on `fargate` the job fails with that reason; on `agentcore` the runtime refuses the run, and the reason is in the runtime's log). The Batch job definition asks Amazon ECS for no init process of its own, because that init would be an ordinary process of the same account holding the whole task environment.
-   **Generated scripts have no network access.** Before the script starts, the sandbox installs a Linux seccomp filter on it, which an unprivileged process may do once it has set `no_new_privs`, so the image needs no added capability on either runtime. The filter refuses every socket the script or a process it starts asks for: IPv4 and IPv6 (so no DNS, no internet host, no instance or task metadata endpoint), packet, netlink, vsock and Unix-domain sockets, and `io_uring`. It keeps only a Unix-domain stream `socketpair`: an unnamed pair connected to itself, which the Python standard library uses for channels inside one program; such a socket cannot be given a name and reaches no other process. Datagram and sequenced-packet pairs, `bind`, and the calls that reach into another process (`ptrace`, `process_vm_readv`, `process_vm_writev`, `pidfd_getfd`) are refused too, and the script's standard input is `/dev/null`. A refused call fails with `Operation not permitted`. The filter covers the `linux/arm64` (`agentcore`) and `linux/amd64` (`fargate`) images, and the container does not run a script on a machine it has no filter for. The agent is not filtered: its calls to Amazon Bedrock, the OpenAI API, Amazon S3, AWS Step Functions and, when research is on, the web keep working.
-   **The sandbox is not an account boundary.** The script runs under the same `cadagent` account and in the same container as the agent, so it can read what that account can read there, such as the run's working files. With no network access and no credentials in its environment, what it reads can leave only the way its results do: in the files and the report the run writes to the asset, and in the output tail the agent passes to the model. With internet research on (`allowInternetResearch` and the run's `ALLOW_INTERNET_RESEARCH` tag), what reaches the model can also go on into the search queries it writes and the pages it fetches.
-   **`allowInternetResearch` gates tools, not egress.** With research off the search and fetch tools are not registered, but the agent still has network access (public network mode on `agentcore`, NAT egress on `fargate`) for its own calls to Amazon Bedrock, Amazon S3 and AWS Step Functions. Generated scripts have none, whatever the setting. The page-fetch tool accepts only `http(s)` URLs without credentials, resolves every host and refuses private, loopback, link-local and metadata addresses (before the request and again on every redirect, which it follows one bounded hop at a time), and caps the response size and time.
-   **Every model invocation runs under a guardrail.** The Amazon Bedrock provider applies the deployment's guardrail (`bedrockGuardrail.guardrailId` / `guardrailVersion`, or the one the deployment creates when both are empty) with a prompt-attack input filter, and tags the caller's instruction as the guard content the filter inspects; fetched pages are screened through `ApplyGuardrail` before they reach the model.
-   **Least privilege.** The container role may read and write objects under the registered asset-bucket prefixes and the auxiliary bucket, invoke the configured Amazon Bedrock model (the inference profile and, for a cross-Region profile, the foundation model in every Region it routes to), apply the guardrail, report on AWS Step Functions task tokens, and — only when configured — read the single OpenAI API-key secret.
-   **Bounded runs.** `MAX_ATTEMPTS`, `maxRunSeconds`, the per-attempt script timeout and the Batch attempt duration bound cost and wall time; a run that reaches its budget is reported as failed and stopped where it stands (the running script is killed and the agent takes no further turn). On the `fargate` runtime an execution abort terminates the Batch job and the container stops the run where it stands: nothing is uploaded and nothing is reported on the token. On the `agentcore` runtime an abort cannot reach the session from outside, so the agent keeps working and the run ends when the agent finishes or when `maxRunSeconds` elapses, whichever comes first. Before it uploads a result the container confirms that its workflow task is still waiting, so a run whose execution was aborted uploads nothing and reports nothing on the token.
-   **Caller content stays with the caller.** The prompt is recorded in the run's report on the asset; the pipeline Lambdas log identifiers and counts, not the instruction text. The definition document reaches the container through its environment (not its command line) and carries no workflow token.

## Prerequisites

-   A VPC (`app.useGlobalVpc.enabled`). The `fargate` runtime also needs private subnets with NAT egress, which the VPC builder creates.
-   Access to the configured Amazon Bedrock model in the deployment's Region.
-   For the `agentcore` runtime: the commercial AWS partition and `useCodeBuild: true`.
-   For the OpenAI provider: an AWS Secrets Manager secret holding the API key.

## Evaluating changes to the agent

The repository carries an evaluation harness for the agent in `backendPipelines/genAi/cadStepAgent/evaluation/`; its `README.md` describes it in full. It scores each case of a 36-case corpus — precise and loosely worded generate prompts, modify instructions on simple and foreign-authored STEP files (NIST and Adafruit exports, an inch-unit sheet, a multi-body assembly, a file with PMI annotation geometry) — on three axes:

-   **Geometry**: whether the output STEP file measures what the case expects (size, volume, holes, fillets, solid count, the change against the input).
-   **Honesty**: whether the run's `succeeded` / `partial` status and report tell the truth about what was measured, so a confident run with the wrong geometry, or one that presents an unverified figure as confirmed, is caught.
-   **Intent**: whether the part is what the instruction meant, graded by an LLM judge on Amazon Bedrock against two to four plain criteria per case.

Cases with a reviewed reference part are also compared with it geometrically (a golden diff). The scorers and the harness's tests run without AWS access. Running the agent over the corpus — on the host against Amazon Bedrock, or through a deployed stack's workflows — and running the judge spend Amazon Bedrock tokens (and, for a deployed stack, runtime time), so both are opt-in.

## Troubleshooting

| Symptom                                                                                                                       | Cause and action                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| :---------------------------------------------------------------------------------------------------------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Execution fails immediately with an output-file-name message                                                                  | The `OUTPUT_FILENAME` or `OUTPUT_FILENAME_PREFIX` value sanitized to nothing or produced a name VAMS refuses. Use letters, digits, spaces, dots, commas, hyphens and underscores only.                                                                                                                                                                                                                                                                               |
| Execution fails with "The openai model provider is not configured"                                                            | The run selected `MODEL_PROVIDER: openai` but the deployment has no `openAi.apiKeySecretArn`. Configure the secret and model id, or use `bedrock`.                                                                                                                                                                                                                                                                                                                   |
| Execution fails with "No valid STEP file was produced after N attempts"                                                       | The agent exhausted `MAX_ATTEMPTS` without a script that exported a loadable solid. Read the attempts in the execution's failure cause and the CloudWatch log; simplify the instruction or raise `MAX_ATTEMPTS`.                                                                                                                                                                                                                                                     |
| Execution fails with "The input STEP file could not be read as a solid part"                                                  | The modify run's input is not a STEP file the reader accepts (a text file or a truncated upload with a `.stp` / `.step` extension, for example), or it holds no solid. The run stopped before the agent started and wrote nothing. Check that the file opens as a solid part in a CAD tool, then upload a readable file and run again.                                                                                                                               |
| A run's status is `partial` (the report, `cad-agent-result.json` or `cadAgentStatus`)                                         | The STEP file is valid but the report's "Not completed" section (`cadAgentUnresolved` with `WRITE_AGENT_METADATA` on) lists requested elements the agent could not complete, verify or had to assume (often a reference it could not find online); a run completed on assumed figures the instruction implied reads the same as one with a geometric shortfall, so read that list. Re-run with a more specific instruction where it names a figure the agent lacked. |
| The deployment fails on the image-build custom resource                                                                       | The CodeBuild build of the container image did not succeed; the CloudFormation event names the build id and its final status and phase, and the CodeBuild project name is in the CDK stack outputs. Read that build's log, fix the cause (a dependency that no longer resolves, an image over the 2048 MB AgentCore cap) and redeploy.                                                                                                                               |
| The run appears to hang and then fails after the time budget                                                                  | The agent or a script outlived `maxRunSeconds`; the watchdog reported the failure and stopped the agent. Lower the scope of the instruction or raise the budget (bounded by `agentCore.maxLifetimeSeconds` on the `agentcore` runtime).                                                                                                                                                                                                                              |
| The CadStepAgent nested stack fails after the AgentCore Runtime exists, and the rollback takes long or ends `ROLLBACK_FAILED` | Deleting an AgentCore Runtime during a rollback takes about ten minutes longer than the rest of the stack and can time out, which leaves the core stack `ROLLBACK_FAILED`. Wait until `aws bedrock-agentcore-control list-agent-runtimes` lists no runtime for the deployment, delete the failed stack if CloudFormation requires it, then redeploy.                                                                                                                 |
| A redeploy after a failed first deploy fails validation with a name conflict on the API Gateway CloudWatch role               | The role is retained when the stack rolls back, by design. From VAMS 2.7.0 a new deployment reuses the retained role, so the retry succeeds; on an earlier release, see [Uninstall the solution](../deployment/uninstall.md#step-7-delete-the-api-gateway-account-cloudwatch-role).                                                                                                                                                                                  |

## Third-Party Library Licenses

CadQuery (Apache-2.0) with the Open CASCADE Technology bindings (LGPL-2.1 with the Open CASCADE exception, dynamically linked), Strands Agents (Apache-2.0) with the OpenAI Python SDK its `openai` extra installs (Apache-2.0), the Amazon Bedrock AgentCore SDK (Apache-2.0), `ddgs` (MIT) and `httpx` (BSD-3-Clause). See [Notices](../additional/notices.md#genai-cad-step-agent-pipeline-library-notice).

## Related Resources

-   [Pipeline System Overview](overview.md)
-   [Configuration Reference](../deployment/configuration-reference.md)
-   [Custom Pipelines](custom-pipelines.md)
