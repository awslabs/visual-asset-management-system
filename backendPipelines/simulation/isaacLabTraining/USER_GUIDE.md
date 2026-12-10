# NVIDIA Isaac Lab VAMS Pipeline - User Guide

## Overview

The Isaac Lab VAMS pipeline enables you to train reinforcement learning policies using NVIDIA Isaac Lab environments on AWS infrastructure. This guide covers how to use built-in environments and upload custom environments and policies.

## Table of Contents

1. [Using Built-in Environments](#using-built-in-environments)
2. [Creating Custom Environments](#creating-custom-environments)
3. [Uploading Custom Environments to VAMS](#uploading-custom-environments-to-vams)
4. [Training with Custom Environments](#training-with-custom-environments)
5. [Using Pre-trained Policies](#using-pre-trained-policies)
6. [Configuration Reference](#configuration-reference)

---

## Using Built-in Environments

Isaac Lab includes 40+ pre-configured environments. The pipeline supports both training new policies and evaluating existing ones.

### Training Mode

Train a new policy from scratch:

```json
{
    "trainingConfig": {
        "mode": "train",
        "task": "Isaac-Ant",
        "numEnvs": 4096,
        "maxIterations": 1500,
        "rlLibrary": "rsl_rl"
    }
}
```

### Evaluation Mode

Evaluate a pre-trained policy. You can specify the checkpoint in three ways:

**Option 1: Relative checkpoint path (recommended)**

Reference a checkpoint within the same asset using a relative path:

```json
{
    "trainingConfig": {
        "mode": "evaluate",
        "task": "Isaac-Cartpole-Direct",
        "checkpointPath": "checkpoints/model_300.pt",
        "numEnvs": 100,
        "numEpisodes": 50,
        "recordVideo": true,
        "rlLibrary": "rsl_rl"
    }
}
```

**Option 2: Full S3 URI**

Specify the complete S3 address of a checkpoint file of the asset the execution runs against,
`s3://<asset bucket>/<asset folder>/<path>`. An address in another asset or bucket, or a file of an asset
stored inside the asset's folder, is rejected before the job starts:

```json
{
    "trainingConfig": {
        "mode": "evaluate",
        "task": "Isaac-Ant",
        "policyS3Uri": "s3://vams-assets-bucket/asset-123/policies/ant_trained.pt",
        "numEnvs": 100,
        "numEpisodes": 50,
        "rlLibrary": "rsl_rl"
    }
}
```

**Option 3: Auto-discovery (legacy)**

Place a `.pt` or `.pth` file in the asset. The pipeline will automatically discover and use the latest checkpoint of the run folder written most recently, preferring files named the way the chosen `rlLibrary` names its checkpoints.

**Key Differences:**

-   **Training**: Produces a trained policy (`.pt` file)
-   **Evaluation**: Requires an existing policy, produces metrics and optional videos

### Available Built-in Environments

Common environments include:

-   `Isaac-Cartpole` and `Isaac-Cartpole-Direct` - Classic cart-pole balancing
-   `Isaac-Ant` - Quadruped locomotion
-   `Isaac-Humanoid` - Humanoid walking
-   `Isaac-Reach-Franka` - Robot arm reaching
-   `Isaac-Lift-Franka` - Object manipulation

Isaac Lab 3.0 ids carry no `-v0` suffix. A few saved 2.x ids are mapped to their 3.0 ids (see the [CLI reference](ISAACLAB_CLI_REFERENCE.md#task-ids)); for any other, look the id up with `./isaaclab.sh list_envs`. Which tasks run on which physics engine is in the [CLI reference](ISAACLAB_CLI_REFERENCE.md#task-support-by-engine).

### Choosing the Physics Engine

The "Physics engine" field selects the engine for the run:

-   **`newton_mjwarp`** (Newton, the default).
-   **`isaacsim_physx`** (PhysX on Isaac Sim), the engine earlier VAMS releases used. Select it to reproduce a run made before the upgrade.

Runs that do not name an engine run on Newton: saved configurations, edited template bodies without the field, JSON input files and Isaac Sim connector launches. Results differ from earlier PhysX runs. A policy trained before the upgrade was trained on PhysX, so evaluating it on Newton is a transfer test and not a like-for-like evaluation. When an evaluation can tell that its checkpoint was trained on the other engine, it prints a note and records it as `physicsNote` in `evaluate-config.json`, and it still runs.

A task that lists presets but not the engine you chose fails at the start with a message naming the options. A task that lists no physics presets (the AutoMate tasks, and most custom or ported environments) runs on the physics it registers: the run log says so and `train-config.json` records `task-default`. Port a custom environment package to Python 3.12 (the Isaac Lab environment runs Python 3.12, and a wheel built for another Python is refused).

**List all environments:**

```bash
python scripts/environments/list_envs.py
```

---

## Creating Custom Environments

### Step 1: Generate Environment Template

Use Isaac Lab's template generator to create a new environment:

```bash
cd /path/to/IsaacLab
./isaaclab.sh --new
```

**Configuration options:**

-   **Location**: Choose "External" (for standalone package)
-   **Workflow**: Choose "Direct" (simpler) or "Manager" (modular)
-   **Framework**: Select RL libraries (rsl_rl, skrl, rl_games)

This creates a project structure:

```
my_custom_env/
├── setup.py
├── my_custom_env/
│   ├── __init__.py
│   ├── my_env.py
│   └── my_env_cfg.py
└── agents/
    └── rsl_rl_ppo_cfg.py
```

### Step 2: Implement Your Environment

Edit `my_env.py` to define your custom task:

```python
from isaaclab.envs import DirectRLEnv, DirectRLEnvCfg

class MyCustomEnv(DirectRLEnv):
    def __init__(self, cfg: DirectRLEnvCfg, **kwargs):
        super().__init__(cfg, **kwargs)
        # Initialize your environment

    def _pre_physics_step(self, actions):
        # Apply actions
        pass

    def _get_observations(self):
        # Return observations
        pass

    def _get_rewards(self):
        # Calculate rewards
        pass

    def _get_dones(self):
        # Determine episode termination
        pass
```

### Step 3: Register Your Environment

In `__init__.py`:

```python
import gymnasium as gym

gym.register(
    id="MyCustom-Robot-v0",
    entry_point=f"{__name__}.my_env:MyCustomEnv",
    disable_env_checker=True,
    kwargs={
        "env_cfg_entry_point": f"{__name__}.my_env_cfg:MyCustomEnvCfg",
        "rsl_rl_cfg_entry_point": f"{agents.__name__}.rsl_rl_ppo_cfg:PPORunnerCfg",
    },
)
```

### Step 4: Test Locally

```bash
# Install in development mode
pip install -e .

# Test training
./isaaclab.sh train --rl_library rsl_rl \
    --task MyCustom-Robot-v0 \
    --num_envs 512 \
    --viz none
```

---

## Uploading Custom Environments to VAMS

### Step 1: Package Your Environment

Create a distributable package:

```bash
cd my_custom_env/

# Option A: Source distribution
python -m build --sdist

# Option B: Tar archive
tar -czf my_custom_env.tar.gz \
    --exclude='*.pyc' \
    --exclude='__pycache__' \
    --exclude='.git' \
    .
```

This creates `dist/my_custom_env-0.1.0.tar.gz`

### Step 2: Upload to VAMS

**Via Web UI:**

1. Navigate to **Assets** in VAMS
2. Click **Upload Asset**
3. Select your package file (`my_custom_env.tar.gz`)
4. Add metadata:
    - **Name**: `my-custom-isaaclab-env`
    - **Type**: `isaaclab-environment`
    - **Description**: Brief description of your environment
5. Click **Upload**

**Via VAMS CLI:**

```bash
# Upload custom environment package to an existing asset
vamscli files upload \
    --database-id <database-id> \
    --asset-id <asset-id> \
    --file dist/my_custom_env-0.1.0.tar.gz \
    --relative-path my_custom_env.tar.gz
```

### Step 3: Note the Asset S3 Path

After upload, note the S3 URI (e.g., `s3://vams-assets-bucket/asset-123/`)

---

## Training with Custom Environments

### Execute Workflow with Custom Environment

Custom environment packages come from the pipeline's saved template. A pipeline administrator adds a
template whose configuration body sets `customEnvironmentPath` (or `customEnvironmentS3Uri`) to the
package uploaded in Step 2; a customized configuration or JSON input file that sets either one is refused
before the job starts. Run that template without customizing its configuration.

```json
{
    "trainingConfig": {
        "task": "MyCustom-Robot-v0",
        "numEnvs": 4096,
        "maxIterations": 5000,
        "rlLibrary": "rsl_rl",
        "seed": 42
    },
    "inputS3AssetFilePath": "s3://vams-assets-bucket/asset-123/"
}
```

**What happens:**

1. Pipeline downloads your custom environment package from S3
2. Installs it in the container: `pip install --no-build-isolation my_custom_env.tar.gz`
3. Your environment registers with Gymnasium
4. Training executes with your custom task
5. Trained policy uploads to S3 output path

### Multi-GPU Training

For larger environments, use multiple GPUs:

```json
{
    "trainingConfig": {
        "task": "MyCustom-Robot-v0",
        "numEnvs": 16384
    }
}
```

---

## Using Pre-trained Policies

### Upload Pre-trained Policy to VAMS

If you have a pre-trained policy to continue training or evaluate:

**Via VAMS Web UI:**

1. Navigate to your asset in VAMS
2. Click **Upload Files**
3. Select your policy checkpoint file (`my_policy.pt`)
4. Upload to a `checkpoints/` folder for organization

**Via VAMS CLI:**

```bash
# Upload policy checkpoint to an existing asset
vamscli files upload \
    --database-id <database-id> \
    --asset-id <asset-id> \
    --file my_policy.pt \
    --relative-path checkpoints/my_policy.pt
```

### Evaluate Policy

To evaluate a trained policy without training:

```json
{
    "trainingConfig": {
        "task": "Isaac-Ant",
        "mode": "evaluate",
        "policyPath": "s3://vams-assets-bucket/asset-123/policies/my_policy.pt",
        "numEnvs": 100
    }
}
```

---

## Configuration Reference

### Training Configuration

Most per-run parameters are declared as template tags on the two shipped templates, so the execute form
renders a field for each and substitutes the value into the configuration body at launch. The
**Template tag** column names that field; a `-` means the parameter is set only by editing the body.

| Parameter                | Template tag | Type    | Default                 | Description                                                                                                                                               |
| ------------------------ | ------------ | ------- | ----------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `mode`                   | -            | string  | `train`                 | Execution mode: `train` or `evaluate`. Fixed by the template, because it is what selects the training or the evaluation pipeline                          |
| `task`                   | `TASK`       | string  | `Isaac-Cartpole-Direct` | Environment task name                                                                                                                                     |
| `rlLibrary`              | `RL_LIBRARY` | string  | `rsl_rl`                | RL framework: `rsl_rl`, `skrl`, `rl_games`. Any other value fails the execution before a GPU node is provisioned, rather than falling back to `rsl_rl`    |
| `physics`                | `PHYSICS`    | string  | `newton_mjwarp`         | Physics engine: `newton_mjwarp` or `isaacsim_physx`. A blank field means Newton                                                                           |
| `seed`                   | `SEED`       | integer | null                    | Random seed for reproducibility; a blank field leaves it unset                                                                                            |
| `customEnvironmentPath`  | -            | string  | -                       | Path to a custom environment package relative to the asset root. Set it in a saved template; a customized configuration or JSON input file cannot set it  |
| `customEnvironmentS3Uri` | -            | string  | -                       | Full S3 URI to the package, a file of the executing asset itself. Set it in a saved template; a customized configuration or JSON input file cannot set it |
| `stageAssetPaths`        | -            | list    | -                       | Files and folders of the executing asset downloaded into `/tmp/assets` (`VAMS_ASSET_FILES_DIR`) before the run, keeping their asset-relative paths        |

**Training Mode Parameters:**

| Parameter       | Template tag     | Type    | Default | Description                     |
| --------------- | ---------------- | ------- | ------- | ------------------------------- |
| `numEnvs`       | `NUM_ENVS`       | integer | 4096    | Number of parallel environments |
| `maxIterations` | `MAX_ITERATIONS` | integer | 1500    | Training iterations             |

**Evaluation Mode Parameters:**

| Parameter         | Template tag        | Type    | Default         | Description                                                                                 |
| ----------------- | ------------------- | ------- | --------------- | ------------------------------------------------------------------------------------------- |
| `checkpointPath`  | `CHECKPOINT_PATH`   | string  | -               | Relative path to checkpoint within asset (e.g., `checkpoints/<executionId>/model_300.pt`)   |
| `policyS3Uri`     | -                   | string  | -               | Full S3 URI to a trained policy (`.pt` file) of the executing asset itself                  |
| `numEnvs`         | `NUM_ENVS`          | integer | 100             | Number of parallel environments                                                             |
| `numEpisodes`     | `NUM_EPISODES`      | integer | 50              | Number of episodes to evaluate                                                              |
| `stepsPerEpisode` | `STEPS_PER_EPISODE` | integer | 1000            | Maximum simulation steps in one episode                                                     |
| `recordVideo`     | `RECORD_VIDEO`      | boolean | false           | Upload the evaluation video to the asset                                                    |
| `physics`         | `PHYSICS`           | string  | `newton_mjwarp` | Physics engine: `newton_mjwarp` or `isaacsim_physx`. Use the engine that trained the policy |

> **Note:** Specify either `checkpointPath` (recommended) or `policyS3Uri`. If neither is provided, the pipeline auto-discovers `.pt` files in the config directory.

### Input/Output Paths

| Parameter              | Type   | Description                                                          |
| ---------------------- | ------ | -------------------------------------------------------------------- |
| `inputS3AssetFilePath` | string | S3 path to the selected input file, read as a JSON run configuration |
| `outputS3Path`         | string | S3 path for trained policy and logs (auto-generated)                 |

### Output Files

After training completes, the following files are added to the asset the run executed against. Both Isaac Lab workflows set `defaultOutputFileBaseExecutionPathExtension` to `/{{executionId}}/`, which inserts a folder named for the workflow execution immediately before each file name:

| Path                              | Description                                                                                                                                             |
| --------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `checkpoints/<executionId>/*`     | Training checkpoints written by the RL library: `model_<n>.pt` for `rsl_rl`, `<name>.pth` for `rl_games`, `agent_<n>.pt` and `best_agent.pt` for `skrl` |
| `<executionId>/metrics.csv`       | Training metrics exported from TensorBoard                                                                                                              |
| `<executionId>/train-config.json` | The run settings                                                                                                                                        |
| `<executionId>/*.txt`             | Converted log files (e.g., git diff files)                                                                                                              |

For evaluation jobs:

| Path                                 | Description                                                                                                                                                                                                                                                                                                                |
| ------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `<executionId>/metrics.csv`          | Evaluation metrics: the TensorBoard export when the run wrote events, otherwise a `metric,value` summary of the run (task, library, physics, environments, and `steps_requested`, the number of steps the playback was asked for). Isaac Lab's built-in play scripts report no episode returns and no measured step count. |
| `<executionId>/evaluate-config.json` | The run settings                                                                                                                                                                                                                                                                                                           |
| `videos/<executionId>/*.mp4`         | Recorded evaluation videos                                                                                                                                                                                                                                                                                                 |
| `<executionId>/*.txt`                | Converted log files                                                                                                                                                                                                                                                                                                        |

`<executionId>` is the workflow execution id, so outputs from several runs on the same asset stay apart. To evaluate a checkpoint a training run wrote, set `checkpointPath` to its path, for example `checkpoints/<executionId>/model_300.pt`.

---

## Best Practices

### Environment Development

1. **Test locally first** - Validate your environment works before uploading to VAMS
2. **Use small `numEnvs`** during development (512-1024) for faster iteration
3. **Include dependencies** - Add all required packages to `setup.py`
4. **Version your environments** - Use semantic versioning in package names

### Training Configuration

1. **Start small** - Begin with fewer environments and iterations to validate
2. **Monitor GPU usage** - Check CloudWatch metrics to optimize `numEnvs`
3. **Use seeds** - Set random seeds for reproducible experiments

### Package Structure

Ensure your package includes:

```
my_custom_env/
├── setup.py              # Package metadata and dependencies
├── README.md             # Documentation
├── my_custom_env/
│   ├── __init__.py       # Environment registration
│   ├── my_env.py         # Environment implementation
│   ├── my_env_cfg.py     # Configuration classes
│   └── assets/           # USD files, meshes, etc.
└── agents/
    └── rsl_rl_ppo_cfg.py # RL algorithm config
```

---

## Troubleshooting

### Environment Not Found

**Error:** `gymnasium.error.UnregisteredEnv: No registered env with id: MyCustom-Robot-v0`

**Solution:**

-   Verify `gym.register()` is called in `__init__.py`
-   Check task name matches exactly (case-sensitive)
-   Ensure package installed successfully (check container logs)

### Import Errors

**Error:** `ModuleNotFoundError: No module named 'my_dependency'`

**Solution:**

-   Add missing dependencies to `setup.py`:

```python
setup(
    name="my_custom_env",
    install_requires=[
        "numpy>=1.20.0",
        "my_dependency>=1.0.0",
    ],
)
```

### GPU Out of Memory

**Error:** `CUDA out of memory`

**Solution:**

-   Reduce `numEnvs` (try 2048 or 1024)
-   Simplify environment (fewer objects, lower resolution)

### Package Installation Failed

**Error:** `Failed to install custom environment package`

**Solution:**

-   Verify package structure is correct
-   Test installation locally: `pip install --no-build-isolation my_custom_env.tar.gz` (the editable
    flag `-e` accepts only a project directory or a version-control URL, never an archive)
-   Check container logs for detailed error messages

---

## Examples

### Example 1: Simple Custom Cartpole Variant

```python
# my_cartpole/my_cartpole/my_env.py
from isaaclab_tasks.direct.cartpole import CartpoleEnv, CartpoleEnvCfg

class MyCartpoleEnvCfg(CartpoleEnvCfg):
    # Modify default configuration
    episode_length_s = 10.0  # Longer episodes
    max_cart_pos = 5.0       # Wider track

class MyCartpoleEnv(CartpoleEnv):
    cfg: MyCartpoleEnvCfg

    def __init__(self, cfg: MyCartpoleEnvCfg, **kwargs):
        super().__init__(cfg, **kwargs)
```

### Example 2: Custom Reward Function

```python
def _get_rewards(self):
    # Custom reward: penalize cart velocity more heavily
    pole_angle = self.joint_pos[:, self.pole_dof_idx]
    cart_vel = self.joint_vel[:, self.cart_dof_idx]

    rewards = {
        "pole_upright": -torch.abs(pole_angle),
        "cart_stationary": -torch.abs(cart_vel) * 2.0,  # Increased penalty
        "alive": 1.0,
    }

    return sum(rewards.values())
```

### Example 3: Workflow Execution

```json
{
    "workflowName": "isaac-lab-training",
    "parameters": {
        "trainingConfig": {
            "task": "MyCartpole",
            "numEnvs": 8192,
            "maxIterations": 3000,
            "rlLibrary": "rsl_rl",
            "seed": 123
        },
        "inputS3AssetFilePath": "s3://vams-assets-bucket/my-cartpole-env/"
    }
}
```

---

## Additional Resources

-   [Isaac Lab Documentation](https://isaac-sim.github.io/IsaacLab/main/)
-   [Isaac Lab Quickstart](https://isaac-sim.github.io/IsaacLab/main/source/setup/quickstart.html)
-   [Creating Custom Environments Tutorial](https://isaac-sim.github.io/IsaacLab/main/source/tutorials/03_envs/create_direct_rl_env.html)
-   [VAMS Documentation](../../../README.md)

---

## Support

For issues or questions:

1. Check CloudWatch logs for detailed error messages
2. Review Isaac Lab documentation for environment development
3. Verify package structure matches template generator output
4. Test custom environments locally before uploading to VAMS
