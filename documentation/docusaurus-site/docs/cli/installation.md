# Installation and Profile Management

This page covers detailed installation steps, multi-profile configuration, configuration file locations, and environment variable overrides for VamsCLI.

## Installation

### Prerequisites

Ensure your system meets the following requirements:

| Requirement | Version | Notes                      |
| ----------- | ------- | -------------------------- |
| Python      | 3.12+   | Required for CLI runtime   |
| pip         | Latest  | Python package installer   |
| Git         | Any     | For cloning the repository |

### Install from the Repository

VamsCLI is installed from the wheel built from this repository.

1. Clone the VAMS repository and create a virtual environment in the CLI directory.

    macOS and Linux:

    ```bash
    git clone https://github.com/awslabs/visual-asset-management-system.git
    cd visual-asset-management-system/tools/VamsCLI
    python3.12 -m venv .venv
    source .venv/bin/activate
    ```

    Windows PowerShell:

    ```powershell
    git clone https://github.com/awslabs/visual-asset-management-system.git
    cd visual-asset-management-system\tools\VamsCLI
    py -3.12 -m venv .venv
    .venv\Scripts\Activate.ps1
    ```

2. Build the wheel and install it from the file.

    macOS and Linux:

    ```bash
    pip install build
    python -m build --wheel
    pip install dist/vamscli-*-py3-none-any.whl
    ```

    Windows PowerShell:

    ```powershell
    pip install build
    python -m build --wheel
    pip install (Get-ChildItem dist\vamscli-*-py3-none-any.whl).FullName
    ```

    `dist/` then holds `vamscli-<version>-py3-none-any.whl`. Before building again, remove `build/` and `dist/`, so the install command matches one file and the wheel holds only the current source (see [Updating VamsCLI](#updating-vamscli)).

3. Verify the installation:

    ```bash
    vamscli --version
    ```

:::tip[Virtual Environment]
Install VamsCLI inside a Python virtual environment to avoid dependency conflicts. A `conda` environment works as well as `venv`: create and activate it (`conda create -n vamscli python=3.13`, then `conda activate vamscli`) and run step 2 in it.
:::

:::note[Installing without a virtual environment]
If you install outside a virtual environment and lack permission to write to the system site-packages, add `--user` to the install command in step 2. If the `vamscli` command is not found afterward, ensure Python's script directory is on your `PATH`, or invoke the CLI with `python -m vamscli`.
:::

### Install for Development

To work on the CLI's code, install it from the source directory in editable mode instead, so a change to the source takes effect without reinstalling:

```bash
cd tools/VamsCLI
pip install -e ".[dev]"
```

### Install from Pre-built Wheel

Organizations can distribute pre-built wheel files for VamsCLI. To install from a wheel file:

```bash
pip install path/to/vamscli-X.X.X-py3-none-any.whl
```

:::note
VamsCLI is not available on PyPI. Only install from trusted organizational sources.
:::

### Building Distribution Packages

To create a distributable wheel file for your organization:

```bash
cd tools/VamsCLI
pip install build
python -m build
```

This creates files in the `dist/` directory: `vamscli-X.X.X-py3-none-any.whl` (wheel) and `vamscli-X.X.X.tar.gz` (source distribution). To rebuild from scratch, remove the previous artifacts first with `rm -rf build/ dist/ *.egg-info/`.

For detailed contributor guidance — code quality tooling, testing, command architecture, and the release process — see [VamsCLI Development](development.md).

### Uninstalling VamsCLI

```bash
pip uninstall vamscli
```

To remove configuration files as well, delete the configuration directory for your platform (see [Configuration File Locations](#configuration-file-locations) below).

### Updating VamsCLI

To update a wheel install after pulling new changes from the repository, remove the previous build output, build the wheel again and install it:

macOS and Linux:

```bash
cd tools/VamsCLI
rm -rf build dist
pip install build
python -m build --wheel
pip install --upgrade --force-reinstall dist/vamscli-*-py3-none-any.whl
```

Windows PowerShell:

```powershell
cd tools\VamsCLI
Remove-Item -Recurse -Force build, dist -ErrorAction SilentlyContinue
pip install build
python -m build --wheel
pip install --upgrade --force-reinstall (Get-ChildItem dist\vamscli-*-py3-none-any.whl).FullName
```

Removing `build/` keeps files deleted from the source out of the new wheel. `--force-reinstall` replaces the installed CLI even when the version has not changed, for example between two commits of one release.

An editable install (`pip install -e .`) links to the source directory, so pulling new code updates the CLI. Re-run the install command to pick up new dependencies.

If your organization distributes the wheel, upgrade by installing the new wheel with `--upgrade`:

```bash
pip install --upgrade path/to/vamscli-X.X.X-py3-none-any.whl
```

## Profile Management

VamsCLI supports multiple profiles, enabling you to work with separate VAMS environments (development, staging, production) from the same workstation. Each profile stores its own configuration, authentication tokens, and saved credentials independently.

### Default Profile

When you run `vamscli setup` without specifying a profile, the configuration is saved to the **default** profile. All commands use the default profile unless you specify otherwise with `--profile`.

### Creating Profiles

Create additional profiles by passing the `--profile` flag during setup:

```bash
vamscli --profile production setup https://prod-vams.example.com
vamscli --profile staging setup https://staging-vams.example.com
```

Each profile must be authenticated independently:

```bash
vamscli --profile production auth login -u admin@example.com
vamscli --profile staging auth login -u dev@example.com
```

### Switching Profiles

Switch the active profile so that subsequent commands use it by default:

```bash
vamscli profile switch production
```

### Listing Profiles

View all configured profiles, their authentication status, and which profile is currently active:

```bash
vamscli profile list
```

### Profile Information

View detailed information about a specific profile, including Amplify configuration, authentication type, and token expiration:

```bash
vamscli profile info production
```

### Viewing the Current Profile

Display the currently active profile and its status:

```bash
vamscli profile current
```

### Deleting Profiles

Remove a profile and all its associated configuration. The default profile cannot be deleted.

```bash
vamscli profile delete test-profile
vamscli profile delete test-profile --force    # Skip confirmation prompt
```

### Profile Name Rules

Profile names must satisfy the following constraints:

-   Between 3 and 50 characters in length
-   Alphanumeric characters, hyphens (`-`), and underscores (`_`) only
-   Cannot be a reserved word: `help`, `version`, or `list`

## Configuration File Locations

VamsCLI stores configuration files in platform-specific directories.

### Storage Paths

| Platform | Base Directory                           |
| -------- | ---------------------------------------- |
| Windows  | `%APPDATA%\vamscli\`                     |
| macOS    | `~/Library/Application Support/vamscli/` |
| Linux    | `~/.config/vamscli/`                     |

### Directory Structure

Within the base directory, each profile has its own subdirectory under `profiles/`:

```
vamscli/
  active_profile.json          # Tracks which profile is currently active
  profiles/
    default/
      config.json              # API Gateway URL, Amplify config, setup metadata
      auth_profile.json        # Authentication tokens, user ID, token type
      credentials.json         # Saved username/password (optional)
    production/
      config.json
      auth_profile.json
      credentials.json
    staging/
      config.json
      auth_profile.json
```

### Configuration Files

| File                | Purpose                                                                                                                  | Created By                                          |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------ | --------------------------------------------------- |
| `config.json`       | API Gateway URL, Amplify configuration, AWS Region, Amazon Cognito User Pool and Client ID, CLI version, setup timestamp | `vamscli setup`                                     |
| `auth_profile.json` | ID token, access token, refresh token, user ID, token type (Cognito or override), expiration, feature switches           | `vamscli auth login` or `vamscli auth set-override` |
| `credentials.json`  | Saved username and password for automatic re-authentication                                                              | `vamscli auth login --save-credentials`             |

:::warning[Credential Security]
The `credentials.json` file stores passwords in plain text on your filesystem. Only use `--save-credentials` on secure workstations. Consider using token override authentication with short-lived tokens for CI/CD environments instead.
:::

## Environment Variable Overrides

VamsCLI reads the following environment variables to override default retry behavior for API throttling (HTTP 429 responses):

| Environment Variable           | Default          | Description                                             |
| ------------------------------ | ---------------- | ------------------------------------------------------- |
| `VAMS_CLI_MAX_RETRY_ATTEMPTS`  | `5`              | Maximum number of retry attempts for throttled requests |
| `VAMS_CLI_INITIAL_RETRY_DELAY` | `1.0` (seconds)  | Initial delay before the first retry                    |
| `VAMS_CLI_MAX_RETRY_DELAY`     | `60.0` (seconds) | Maximum delay between retries                           |

Example:

```bash
export VAMS_CLI_MAX_RETRY_ATTEMPTS=10
export VAMS_CLI_INITIAL_RETRY_DELAY=2.0
vamscli assets list -d my-database --auto-paginate
```

## Terminal Encoding

VamsCLI uses Unicode characters for status indicators in CLI output. It writes UTF-8 on standard output and standard error regardless of the system code page, so commands succeed on any terminal and when output is redirected to a file or piped to another process. No environment variable is required.

### Windows

Windows Terminal and the Visual Studio Code integrated terminal display the status indicators as intended. A legacy Command Prompt using a raster font may draw an unsupported character as a box or a question mark; this affects only how the character is drawn, and the command still completes and reports the same exit code.

### macOS and Linux

Most terminal emulators on macOS and Linux use UTF-8 encoding by default. No additional configuration is required.

## Next Steps

-   [Getting Started](getting-started.md) -- Quick setup and first commands
-   [Command Reference](command-reference.md) -- Complete reference for all commands
-   [Automation and Scripting](automation.md) -- CI/CD integration, scripting patterns, and JSON output
