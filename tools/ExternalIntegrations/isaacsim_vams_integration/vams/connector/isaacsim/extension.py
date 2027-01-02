"""
VAMS Connector Isaac Sim Extension.

Registers the VAMS Connector as an Omniverse Kit extension with a UI window
for browsing VAMS databases/assets/files, importing 3D assets (USD, URDF,
MJCF), executing processing workflows, and uploading scenes.
"""

import asyncio
import logging
import os
import re
import tempfile

import carb
import omni.ext
import omni.kit.app
import omni.ui as ui

from .connector import IsaacVAMSConnector, MalformedXmlError, _free_prim_path, _prim_name
from .asset_paths import stored_key_path_in_asset
from .content_connection import (
    ContentConnectionError,
    VamsContentConnection,
    content_browser_api,
    ensure_future,
    read_profile_token,
)
from .vams_cli_service import (
    PipelineTemplate,
    VamsAccessDeniedError,
    VamsCliError,
    VamsCliVersionError,
    VamsNotInstalledError,
    VamsProfileNotSetupError,
)

logger = logging.getLogger(__name__)

SETTING_PROFILE = "/exts/vams.connector.isaacsim/profile"
SETTING_VAMSCLI_PATH = "/exts/vams.connector.isaacsim/vamscli_path"
# Shows VAMS in the Content window under Omniverse Storage once signed in (Isaac Sim 6.1+). Off by default.
SETTING_CONTENT_WINDOW = "/exts/vams.connector.isaacsim/content_window"
# How often, with the Content window connection on, the extension checks for a sign-in that lands after startup.
SIGN_IN_WATCH_SECONDS = 30

_USD_EXTENSIONS = (".usd", ".usda", ".usdc", ".usdz")
_URDF_EXTENSIONS = (".urdf",)
_MJCF_EXTENSIONS = (".mjcf", ".xml")

LABEL_WIDTH = 120
VERTICAL_SPACING = 5
HORIZONTAL_SPACING = 4
# Longest workflow name/description text; the workflow panel scrolls sideways to fit its longest row.
_WF_TEXT_CHARS = 48
_CHECK = "* "
_NOCHECK = "  "
# Follows the CLI's own error on the status line when VAMS refused a session the extension took over
# from the CLI profile. On an EDH Workstations desktop, whose sign-in at desktop login writes its log
# and markers under ~/.vams/hosts/<instance-id>/ for the desktop's own profile edh-<instance-id>, the
# refusal usually means that sign-in has not completed yet or its key has expired:
_SIGN_IN_PENDING = ("if this desktop was just started, its VAMS sign-in may not have completed; select "
                    "Refresh Databases later. If the sign-in has expired, renew the workstation's lease "
                    "in VAMS, or sign in under Authentication")
# Anywhere else, the session was signed in some other way, so only signing in again helps:
_TAKEN_OVER_REFUSED = "the session this extension took over was refused; sign in under Authentication"
# A desktop's own CLI profile, as the EDH Workstations desktop sign-in names it.
_DESKTOP_PROFILE = re.compile(r"^edh-(i-[0-9a-f]{8,17})$")
# A run refused for a template tag with no value; the connector does not collect template tags.
_TEMPLATE_TAG_REFUSAL = re.compile(r"tag '[^']*' is required")
_CHOOSE_TEMPLATE = "Choose a template"

try:
    from isaacsim.gui.components.style import get_style as _get_nvidia_style
    _HAS_ISAAC_STYLE = True
except ImportError:
    _HAS_ISAAC_STYLE = False


def _get_style():
    return _get_nvidia_style() if _HAS_ISAAC_STYLE else {}


def _desktop_sign_in_ran(profile, home=None):
    """Whether ``profile`` is an EDH Workstations desktop's own profile whose sign-in ran on this boot
    or an earlier one: its host directory holds the sign-in's log and no marker saying the desktop has
    no VAMS session. Read from local files only."""
    match = _DESKTOP_PROFILE.match(profile or "")
    if not match:
        return False
    host_dir = os.path.join(home or os.path.expanduser("~"), ".vams", "hosts", match.group(1))
    return (os.path.isfile(os.path.join(host_dir, "session-bootstrap.log"))
            and not os.path.exists(os.path.join(host_dir, "session-none")))


def _defer(fn):
    sub = None
    def _on_update(_e):
        sub.unsubscribe()
        fn()
    sub = omni.kit.app.get_app().get_update_event_stream().create_subscription_to_pop(
        _on_update, name="vams_defer"
    )


def _section(title, collapsed=False):
    return ui.CollapsableFrame(
        title=title, height=0, collapsed=collapsed,
        style=_get_style(), style_type_name_override="CollapsableFrame",
        horizontal_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_AS_NEEDED,
        vertical_scrollbar_policy=ui.ScrollBarPolicy.SCROLLBAR_ALWAYS_ON,
    )


def _status_color(s):
    sl = s.lower()
    # A QUEUED run is waiting for a slot (the workflow execution queue): in progress, not failed.
    if "running" in sl or "pending" in sl or "started" in sl or "queued" in sl:
        return 0xFF44AAFF
    if "succeeded" in sl or "completed" in sl:
        return 0xFF44CC44
    return 0xFFDD6644


def _file_type(name):
    ll = name.lower()
    if any(ll.endswith(e) for e in _USD_EXTENSIONS):
        return "usd"
    if any(ll.endswith(e) for e in _URDF_EXTENSIONS):
        return "urdf"
    if any(ll.endswith(e) for e in _MJCF_EXTENSIONS):
        return "mjcf"
    return "other"


def _bounded(text):
    return text if len(text) <= _WF_TEXT_CHARS else text[:_WF_TEXT_CHARS - 3] + "..."


def _workflow_button(wf):
    """A workflow list button's text and tooltip. Text cut to fit is carried whole in the tooltip."""
    label = wf.workflow_name or wf.workflow_id
    text = f"{label} - {wf.description}" if wf.description else label
    tooltip = f"ID: {wf.workflow_id}  |  DB: {wf.database_id}"
    if _bounded(text) != text:
        tooltip = f"{tooltip}\n{text}"
    return f"  {_bounded(text)}", tooltip


def _execution_file_label(stored_key, location_key):
    """What an execution row shows for its input file: ``(text, tooltip)``. The stored key is read against the
    asset's stored location, never assumed to start with the asset id. When the location is unknown or does
    not hold the key, the key is shown as stored and the tooltip says so. An empty key, or the asset's own
    folder, shows a dash (the whole asset)."""
    key = stored_key or ""
    path = stored_key_path_in_asset(key, location_key)
    if path is not None:
        return ("-" if path == "/" else path), f"Stored key: {key}"
    if key.strip("/") == "":
        return "-", ""
    return key, f"Stored key (path in the asset unavailable): {key}"


def _choose_template_status(step):
    return f"Choose a template for {step.label} before running"


class _PipelineStep:
    """One pipeline of the workflow in the Execute view: its record and templates, read once for the
    view, and the template chosen for it."""

    def __init__(self, ref, workflow_database_id):
        self.pipeline_id = ref.get("pipelineId", "")
        self.database_id = ref.get("pipelineDatabaseId") or workflow_database_id
        self.ref_template_id = ref.get("defaultTemplateId") or ""
        self.pipeline = None
        self.templates = []
        self.templates_error = None
        # Index in the template choice; 0 is its "Choose a template" entry.
        self.choice = 0

    @property
    def label(self):
        return (self.pipeline.pipeline_name if self.pipeline else "") or self.pipeline_id

    @property
    def chosen(self):
        return self.templates[self.choice - 1] if self.choice else None

    @property
    def fallback(self):
        """The template the service runs this pipeline with when the run names none: the workflow
        reference's defaultTemplateId, else, for a pipeline that requires one, its isDefault
        template."""
        if self.ref_template_id:
            return next((t for t in self.templates if t.template_id == self.ref_template_id),
                        PipelineTemplate(template_id=self.ref_template_id))
        if self.pipeline and self.pipeline.requires_template:
            return next((t for t in self.templates if t.is_default), None)
        return None

    @property
    def needs_choice(self):
        return (self.pipeline is not None and self.pipeline.requires_template
                and self.templates_error is None and self.fallback is None)

    @property
    def template(self):
        return self.chosen or self.fallback


class VamsConnectorExtension(omni.ext.IExt):

    def on_startup(self, ext_id: str):
        logger.info("VAMS Connector extension starting: %s", ext_id)
        self._ext_id = ext_id

        settings = carb.settings.get_settings()
        profile = settings.get(SETTING_PROFILE) or "default"
        vamscli_path = settings.get(SETTING_VAMSCLI_PATH) or None
        self._profile = profile
        self._vamscli_path = vamscli_path
        content_window = settings.get(SETTING_CONTENT_WINDOW)
        # Off unless set: adding the entry writes to the user's omniverse.toml (the Content window keeps its
        # connections there), which the user turns on by this setting. The EDH isaacsim image sets it.
        self._content_window_enabled = bool(content_window)
        self._content = None

        self._connector = None
        self._window = None

        try:
            self._connector = IsaacVAMSConnector(profile=profile, vamscli_path=vamscli_path)
        except VamsNotInstalledError as e:
            logger.error("VAMS CLI not installed: %s", e)
            self._show_error_window(
                "VAMS CLI Not Found",
                "The VAMS CLI (vamscli) is not installed or not on PATH.\n\n"
                "Install it from the VAMS repository (VamsCLI is not published on PyPI):\n"
                "  pip install -e <path-to-VAMS>/tools/VamsCLI\n\n"
                "Or set the path in extension settings:\n"
                f"  {SETTING_VAMSCLI_PATH}",
            )
            return

        try:
            self._connector._cli.check_cli_version()
        except VamsCliVersionError as e:
            logger.error("VAMS CLI too old: %s", e)
            self._show_error_window("VAMS CLI Too Old", str(e))
            return
        except VamsNotInstalledError as e:
            logger.error("VAMS CLI not installed: %s", e)
            self._show_error_window("VAMS CLI Not Found", str(e))
            return

        self._init_state()
        self._build_window()
        _defer(self._check_existing_session)

    def _init_state(self):
        self._databases = []
        self._assets = []
        self._files = []
        self._workflows = []
        self._workflow_executions = []
        self._selected_db = None
        self._selected_asset = None
        self._selected_file = None
        self._selected_workflow = None
        self._wf_steps = []
        self._wf_problems = []
        self._export_name_model = ui.SimpleStringModel()
        self._export_desc_model = ui.SimpleStringModel()
        # A session the CLI profile already held; shutting down leaves it signed in.
        self._session_adopted = False

        # Frame / stack references (set during _build_window)
        self._auth_frame = None
        self._db_frame = None
        self._asset_frame = None
        self._file_frame = None
        self._action_frame = None
        self._wf_frame = None
        self._export_frame = None
        self._status_label = None
        self._db_stack = None
        self._asset_stack = None
        self._file_stack = None
        self._action_stack = None
        self._wf_stack = None
        self._export_stack = None

    def _adopt_existing_session(self):
        """Takes over a session the CLI profile already holds, such as the one a workstation signs in
        at desktop login. That sign-in can finish after the extension starts, so browsing checks for
        one again until it is found."""
        try:
            status = self._connector.get_auth_status()
            if status.user_id and self._username_model:
                self._username_model.set_value(status.user_id)
            if not status.authenticated or status.is_expired:
                return False
            self._connector._authenticated = True
            self._session_adopted = True
            self._set_status(f"Authenticated as {status.user_id}")
            if self._auth_frame:
                self._auth_frame.collapsed = True
            return True
        except Exception:
            return False

    def _check_existing_session(self):
        if self._adopt_existing_session():
            self._start_content_connection()
            self._load_databases()
        else:
            self._watch_for_late_sign_in()

    def _watch_for_late_sign_in(self):
        """With the Content window connection on and no sign-in at startup, checks the CLI profile every
        SIGN_IN_WATCH_SECONDS and takes the sign-in over when one appears: an EDH desktop's sign-in that lands
        after Isaac Sim started, or a ``vamscli auth login`` run in a terminal. The check runs off Kit's main
        thread and stops at a sign-in in this window, at sign-out and at shutdown."""
        if not getattr(self, "_content_window_enabled", False) or getattr(self, "_sign_in_watching", False):
            return
        self._sign_in_watching = True
        ensure_future(self._late_sign_in_watch())

    async def _late_sign_in_watch(self):
        try:
            while self._connector is not None and not self._connector._authenticated:
                await asyncio.sleep(SIGN_IN_WATCH_SECONDS)
                if self._connector is None or self._connector._authenticated:
                    return
                token = await asyncio.get_running_loop().run_in_executor(
                    None, lambda: read_profile_token(self._profile, getattr(self, "_vamscli_path", None)))
                if token and self._connector is not None and not self._connector._authenticated:
                    if self._adopt_existing_session():
                        self._start_content_connection()
                        self._load_databases()
                        return
        finally:
            self._sign_in_watching = False

    # =========================================================================
    # Content window connection
    # =========================================================================

    def _start_content_connection(self):
        """Shows VAMS in the Content window (Omniverse Storage > VAMS). A failure leaves the VAMS window working."""
        current = getattr(self, "_content", None)
        if not getattr(self, "_content_window_enabled", False):
            return
        if current is not None and current.running:
            # A new sign-in: the client library may hold a refused one, so connect again with the new one.
            current.reconnect()
            return
        try:
            import omni.client
        except ImportError:
            return
        self._content = VamsContentConnection(self._profile, self._vamscli_path, omni_client=omni.client,
                                              content_browser_api=content_browser_api())
        try:
            self._content.start()
            logger.info("VAMS is in the Content window under Omniverse Storage > VAMS")
        except ContentConnectionError as error:
            logger.warning("VAMS Content window connection not started: %s", error)
            self._content = None

    def _stop_content_connection(self):
        content, self._content = getattr(self, "_content", None), None
        if content is not None:
            content.stop()

    def on_shutdown(self):
        logger.info("VAMS Connector extension shutting down")
        self._stop_content_connection()
        if self._connector and self._connector._authenticated and not self._session_adopted:
            try:
                self._connector.logout()
            except Exception:
                pass
        self._connector = None
        if self._window:
            self._window.destroy()
            self._window = None

    # =========================================================================
    # Window
    # =========================================================================

    def _build_window(self):
        self._window = ui.Window(
            title="VAMS Connector", width=500, height=640, visible=True,
            dockPreference=ui.DockPreference.LEFT_BOTTOM,
        )
        self._username_model = ui.SimpleStringModel()
        self._credential_model = ui.SimpleStringModel()

        with self._window.frame:
            with ui.ScrollingFrame():
                with ui.VStack(spacing=VERTICAL_SPACING, height=0):
                    self._build_auth()
                    self._build_status_bar()
                    self._build_db_browser()
                    self._build_asset_browser()
                    self._build_file_browser()
                    self._build_actions()
                    self._build_workflows()
                    self._build_export()

    def _build_auth(self):
        self._auth_frame = _section("Authentication", collapsed=False)
        with self._auth_frame:
            with ui.VStack(spacing=VERTICAL_SPACING, height=0):
                with ui.HStack(height=22):
                    ui.Label("Username", width=LABEL_WIDTH)
                    ui.StringField(model=self._username_model)
                with ui.HStack(height=22):
                    ui.Label("Password / Token", width=LABEL_WIDTH)
                    ui.StringField(model=self._credential_model, password_mode=True)
                with ui.HStack(height=24, spacing=HORIZONTAL_SPACING):
                    ui.Spacer(width=LABEL_WIDTH)
                    ui.Button("Login (Cognito)", clicked_fn=lambda: _defer(self._on_login),
                              tooltip="Authenticate with Cognito username/password")
                    ui.Button("Login (Token/Key)", clicked_fn=lambda: _defer(self._on_login_token),
                              tooltip="Authenticate with IDP JWT token or VAMS API key")
                    ui.Button("Logout", width=55, clicked_fn=lambda: _defer(self._on_logout))

    def _build_status_bar(self):
        with ui.ZStack(height=0):
            ui.Rectangle(style={"background_color": 0xFF1A1A2E, "border_radius": 3})
            with ui.VStack(height=0):
                ui.Spacer(height=4)
                self._status_label = ui.Label(
                    "  Not authenticated", word_wrap=True,
                    style={"color": 0xFFAAAAAA, "font_size": 12}
                )
                ui.Spacer(height=4)

    def _build_db_browser(self):
        self._db_frame = _section("Database Browser", collapsed=True)
        with self._db_frame:
            with ui.VStack(spacing=2, height=0):
                ui.Button("Refresh Databases", height=22,
                          clicked_fn=lambda: _defer(self._load_databases))
                self._db_stack = ui.VStack(spacing=2, height=0)

    def _build_asset_browser(self):
        self._asset_frame = _section("Asset Browser", collapsed=True)
        with self._asset_frame:
            with ui.VStack(spacing=2, height=0):
                ui.Button("Refresh Assets", height=22,
                          clicked_fn=lambda: _defer(self._reload_assets))
                self._asset_stack = ui.VStack(spacing=2, height=0)

    def _build_file_browser(self):
        self._file_frame = _section("File Browser", collapsed=True)
        with self._file_frame:
            with ui.VStack(spacing=2, height=0):
                ui.Button("Refresh Files", height=22,
                          clicked_fn=lambda: _defer(self._reload_files))
                self._file_stack = ui.VStack(spacing=2, height=0)

    def _build_actions(self):
        self._action_frame = _section("Actions", collapsed=True)
        with self._action_frame:
            self._action_stack = ui.VStack(spacing=VERTICAL_SPACING, height=0)

    def _build_workflows(self):
        self._wf_frame = _section("Workflows", collapsed=True)
        with self._wf_frame:
            self._wf_stack = ui.VStack(spacing=VERTICAL_SPACING, height=0)

    def _build_export(self):
        self._export_frame = _section("Export / Upload", collapsed=True)
        with self._export_frame:
            self._export_stack = ui.VStack(spacing=VERTICAL_SPACING, height=0)

    # =========================================================================
    # Helpers
    # =========================================================================

    def _set_status(self, text):
        if self._status_label:
            self._status_label.text = f"  {text}"
            self._status_label.tooltip = text

    def _failure_status(self, prefix, error):
        """The status line for a failed call: the CLI's error, and for a refusal of a session taken over
        from the CLI profile, how to recover. Only an EDH Workstations desktop whose sign-in ran gets
        the desktop sign-in and lease advice; any other session gets the neutral sentence."""
        if self._session_adopted and isinstance(error, VamsAccessDeniedError):
            if _desktop_sign_in_ran(getattr(self, "_profile", None)):
                return f"{prefix}: {error} - {_SIGN_IN_PENDING}"
            return f"{prefix}: {error} - {_TAKEN_OVER_REFUSED}"
        return f"{prefix}: {error}"

    # =========================================================================
    # Auth
    # =========================================================================

    def _on_login(self):
        username = self._username_model.get_value_as_string()
        credential = self._credential_model.get_value_as_string()
        if not username or not credential:
            self._set_status("Enter username and password/token")
            return
        self._set_status("Authenticating...")
        if self._connector.login(username, credential):
            self._session_adopted = False
            self._set_status(f"Authenticated as {username}")
            if self._auth_frame:
                self._auth_frame.collapsed = True
            _defer(self._start_content_connection)
            _defer(self._load_databases)
        else:
            self._set_status("Authentication failed")

    def _on_login_token(self):
        user_id = self._username_model.get_value_as_string()
        token = self._credential_model.get_value_as_string()
        if not user_id or not token:
            self._set_status("Enter user ID and JWT token or VAMS API key (vams_...)")
            return
        self._set_status("Authenticating with token override...")
        if self._connector.login_with_token(user_id, token):
            self._session_adopted = False
            kind = "API key" if token.startswith("vams_") else "token"
            self._set_status(f"Authenticated as {user_id} ({kind})")
            if self._auth_frame:
                self._auth_frame.collapsed = True
            _defer(self._start_content_connection)
            _defer(self._load_databases)
        else:
            self._set_status("Token/API key authentication failed")

    def _on_logout(self):
        self._stop_content_connection()
        self._connector.logout()
        self._session_adopted = False
        self._selected_db = None
        self._selected_asset = None
        self._selected_file = None
        if self._auth_frame:
            self._auth_frame.collapsed = False
        for frame in (self._db_frame, self._asset_frame, self._file_frame,
                      self._action_frame, self._wf_frame, self._export_frame):
            if frame:
                frame.collapsed = True
        for stack in (self._db_stack, self._asset_stack, self._file_stack,
                      self._action_stack, self._wf_stack, self._export_stack):
            if stack:
                stack.clear()
        self._set_status("Logged out")

    # =========================================================================
    # Database Browser
    # =========================================================================

    def _load_databases(self):
        if not self._connector._authenticated and self._adopt_existing_session():
            # Refresh Databases took over a sign-in that landed after startup: show it in the Content window too.
            self._start_content_connection()
        self._set_status("Loading databases...")
        try:
            self._databases = self._connector.list_databases()
        except VamsCliError as e:
            self._set_status(self._failure_status("Error", e))
            return
        self._populate_db_list()
        if self._db_frame:
            self._db_frame.collapsed = False
        self._set_status(f"{len(self._databases)} database(s)")

    def _populate_db_list(self):
        if not self._db_stack:
            return
        self._db_stack.clear()
        with self._db_stack:
            for db in self._databases:
                is_sel = self._selected_db and self._selected_db.database_id == db.database_id
                with ui.HStack(height=24, spacing=HORIZONTAL_SPACING):
                    ui.Button(
                        f"  {_CHECK if is_sel else _NOCHECK}{db.database_id}",
                        clicked_fn=lambda d=db: _defer(lambda: self._select_database(d)),
                        tooltip=db.description or "",
                        style={"Button": {"background_color": 0xFF3A4A6A}} if is_sel else {},
                    )
                    ui.Label(f"{db.asset_count}", width=40,
                             style={"font_size": 11, "color": 0xFF888888})

    def _select_database(self, db):
        self._selected_db = db
        self._selected_asset = None
        self._selected_file = None
        self._populate_db_list()
        self._set_status(f"Database: {db.database_id}")
        # Collapse DB browser, open Asset browser
        if self._db_frame:
            self._db_frame.collapsed = True
        self._load_assets()

    # =========================================================================
    # Asset Browser
    # =========================================================================

    def _load_assets(self):
        if not self._selected_db:
            return
        self._set_status(f"Loading assets from {self._selected_db.database_id}...")
        try:
            self._assets = self._connector.list_assets(self._selected_db.database_id)
        except VamsCliError as e:
            self._set_status(self._failure_status("Error", e))
            return
        self._populate_asset_list()
        if self._asset_frame:
            self._asset_frame.collapsed = False
        self._set_status(f"{len(self._assets)} asset(s) in {self._selected_db.database_id}")

    def _reload_assets(self):
        if not self._selected_db:
            self._set_status("Select a database first")
            return
        self._load_assets()

    def _populate_asset_list(self):
        if not self._asset_stack:
            return
        self._asset_stack.clear()
        with self._asset_stack:
            for asset in self._assets:
                is_sel = self._selected_asset and self._selected_asset.asset_id == asset.asset_id
                ui.Button(
                    f"  {_CHECK if is_sel else _NOCHECK}{asset.asset_name}",
                    height=24,
                    clicked_fn=lambda a=asset: _defer(lambda: self._select_asset(a)),
                    tooltip=f"ID: {asset.asset_id}\n{asset.description}" if asset.description else asset.asset_id,
                    style={"Button": {"background_color": 0xFF3A4A6A}} if is_sel else {},
                )

    def _select_asset(self, asset):
        self._selected_asset = asset
        self._selected_file = None
        self._populate_asset_list()
        self._set_status(f"Asset: {asset.asset_name}")
        # Collapse Asset browser, open File browser
        if self._asset_frame:
            self._asset_frame.collapsed = True
        self._load_files()

    # =========================================================================
    # File Browser
    # =========================================================================

    def _load_files(self):
        if not self._selected_db or not self._selected_asset:
            return
        self._set_status(f"Loading files from {self._selected_asset.asset_name}...")
        try:
            self._files = self._connector.list_files(
                self._selected_db.database_id, self._selected_asset.asset_id
            )
        except VamsCliError as e:
            self._set_status(self._failure_status("Error", e))
            return
        self._show_files()

    def _show_files(self):
        self._populate_file_list()
        if self._file_frame:
            self._file_frame.collapsed = False
        if self._action_frame:
            self._action_frame.collapsed = False
        self._refresh_action_panel()
        self._refresh_export_panel()
        self._show_wf_placeholder()
        file_count = sum(1 for f in self._files
                         if not f.is_folder and (f.relative_path or f.file_name).strip("/"))
        self._set_status(f"{file_count} file(s) in {self._selected_asset.asset_name}")

    def _reload_files(self):
        if not self._selected_db or not self._selected_asset:
            self._set_status("Select a database and asset first")
            return
        self._load_files()

    def _populate_file_list(self):
        if not self._file_stack:
            return
        self._file_stack.clear()
        with self._file_stack:
            for f in self._files:
                label = (f.relative_path or f.file_name).strip("/")
                if not label:
                    continue
                if f.is_folder:
                    ui.Label(f"    {label}/", height=20, style={"font_size": 12, "color": 0xFF999999})
                    continue
                ft = _file_type(label)
                is_sel = self._selected_file is f
                icon = ">" if ft != "other" else "-"
                color = 0xFFAAFFAA if ft != "other" else 0xFFCCCCCC
                ui.Button(
                    f"  {_CHECK if is_sel else _NOCHECK}{icon} {label}",
                    height=24,
                    clicked_fn=lambda fobj=f: _defer(lambda: self._select_file(fobj)),
                    tooltip=f"{f.size:,} B" if f.size else "",
                    style={"Button": {"background_color": 0xFF3A4A6A}} if is_sel else {},
                )

    def _select_file(self, f):
        self._selected_file = f
        self._populate_file_list()
        label = (f.relative_path or f.file_name).strip("/")
        self._set_status(f"File: {label}")
        self._refresh_action_panel()

    # =========================================================================
    # Actions (context-sensitive based on selection)
    # =========================================================================

    def _refresh_action_panel(self):
        if not self._action_stack:
            return
        self._action_stack.clear()
        with self._action_stack:
            if self._selected_file and not self._selected_file.is_folder:
                self._build_file_actions()
            elif self._selected_asset:
                ui.Label("  Select a file above for import/download actions.",
                         height=22, style={"color": 0xFF888888})

    def _build_file_actions(self):
        f = self._selected_file
        label = (f.relative_path or f.file_name).strip("/")
        ft = _file_type(label)
        size_str = f"{f.size:,} B" if f.size else ""
        ui.Label(f"  {label}  ({size_str})", height=20, style={"font_size": 13})
        ui.Label(f"  Type: {ft.upper()}", height=16,
                 style={"font_size": 11, "color": 0xFF999999})

        with ui.VStack(spacing=3, height=0):
            if ft == "usd":
                ui.Button("Open Stage (replace entire scene)",
                          height=26,
                          clicked_fn=lambda: _defer(lambda: self._on_load_file(f)),
                          tooltip="Download this USD file and open it as a new stage, replacing the current scene")
                ui.Button("Add USD Reference (add to current scene)",
                          height=26,
                          clicked_fn=lambda: _defer(lambda: self._on_add_usd_reference(f)),
                          tooltip="Download this USD file and add it as a prim reference into the current stage")
            elif ft == "urdf":
                ui.Button("Import URDF (add to current scene)",
                          height=26,
                          clicked_fn=lambda: _defer(lambda: self._on_import_urdf(f)),
                          tooltip="Download and import this URDF robot description into the current stage")
            elif ft == "mjcf":
                ui.Button("Import MJCF (add to current scene)",
                          height=26,
                          clicked_fn=lambda: _defer(lambda: self._on_import_mjcf(f)),
                          tooltip="Download and import this MuJoCo model into the current stage")
            ui.Button("Download Only (save to disk)",
                      height=26,
                      clicked_fn=lambda: _defer(lambda: self._on_download_file(f)),
                      tooltip="Download this file into ~/vams_downloads, under its path within the asset, without importing it")

    # =========================================================================
    # Workflows
    # =========================================================================

    def _wf_header_text(self):
        """Return the header label for the workflow section."""
        if not self._selected_db or not self._selected_asset:
            return ""
        return f"  {self._selected_asset.asset_name}  [{self._selected_db.database_id}]"

    def _show_wf_placeholder(self):
        """Show the workflow section with a Refresh button but no data loaded yet."""
        if not self._wf_stack:
            return
        self._wf_stack.clear()
        with self._wf_stack:
            if not self._selected_db or not self._selected_asset:
                ui.Label("  Select an asset first.", height=22, style={"color": 0xFF888888})
                return
            ui.Label(self._wf_header_text(), height=20, style={"font_size": 13})
            ui.Button("Refresh Workflows & Executions", height=24,
                      clicked_fn=lambda: _defer(self._refresh_wf_panel))

    def _refresh_wf_panel(self):
        if not self._wf_stack:
            return
        if not self._selected_db or not self._selected_asset:
            self._show_wf_placeholder()
            return
        self._set_status("Loading workflows...")
        db_id = self._selected_db.database_id
        asset_id = self._selected_asset.asset_id

        # Fetch workflows from GLOBAL + selected database. Disabled workflows are listed too, so an
        # empty panel can say WHY it is empty: a denied or expired request, a database with no
        # workflows, and a database whose workflows are all disabled are three different situations
        # that a swallowed error renders identically.
        all_wfs, seen, load_errors, unrunnable = [], set(), [], 0
        for qdb in ["GLOBAL"] + ([db_id] if db_id != "GLOBAL" else []):
            try:
                listed = self._connector.list_workflows(qdb, include_unrunnable=True)
            except VamsCliError as e:
                load_errors.append(f"{qdb}: {e}")
                continue
            for wf in listed:
                key = (wf.workflow_id, wf.database_id)
                if key in seen:
                    continue
                seen.add(key)
                if wf.is_runnable:
                    all_wfs.append(wf)
                else:
                    unrunnable += 1
        self._workflows = all_wfs

        execution_error = None
        try:
            self._workflow_executions = self._connector.list_workflow_executions(db_id, asset_id)
        except VamsCliError as e:
            self._workflow_executions = []
            execution_error = str(e)

        # The asset's stored location, read once: an execution's stored input key is read against it.
        location_key = None
        if self._workflow_executions:
            try:
                location_key = (self._connector.get_asset(db_id, asset_id).get("assetLocation") or {}).get("Key")
            except (VamsCliError, AttributeError):
                location_key = None

        self._selected_workflow = None
        self._wf_stack.clear()
        with self._wf_stack:
            ui.Label(self._wf_header_text(), height=20, style={"font_size": 13})
            ui.Label(f"  Fetched from: GLOBAL, {db_id}", height=16,
                     style={"font_size": 10, "color": 0xFF888888})
            for message in load_errors:
                ui.Label(f"  Error: {message}", height=18,
                         style={"font_size": 11, "color": 0xFFDD6644})
            if not self._workflows:
                if load_errors:
                    ui.Label("  Workflow list unavailable - see the error(s) above.",
                             height=20, style={"color": 0xFF888888})
                elif unrunnable:
                    ui.Label(f"  {unrunnable} workflow(s) found, all disabled.",
                             height=20, style={"color": 0xFF888888})
                else:
                    ui.Label("  No workflows found.", height=20, style={"color": 0xFF888888})
            else:
                for wf in self._workflows:
                    text, tooltip = _workflow_button(wf)
                    with ui.HStack(height=24, spacing=HORIZONTAL_SPACING):
                        ui.Button(
                            text,
                            clicked_fn=lambda w=wf: _defer(lambda: self._show_wf_execute(w)),
                            tooltip=tooltip,
                        )
                        ui.Label(wf.database_id, width=80,
                                 style={"font_size": 10, "color": 0xFF777777})
                if unrunnable:
                    ui.Label(f"  {unrunnable} disabled workflow(s) not shown.",
                             height=16, style={"font_size": 10, "color": 0xFF888888})

            ui.Spacer(height=4)
            with ui.HStack(height=22, spacing=HORIZONTAL_SPACING):
                ui.Label(f"  Execution History ({len(self._workflow_executions)})",
                         height=20, style={"font_size": 13})
                ui.Button("Refresh", width=60, height=20,
                          clicked_fn=lambda: _defer(self._refresh_wf_panel))
            if execution_error:
                ui.Label(f"  Error: {execution_error}", height=18,
                         style={"font_size": 11, "color": 0xFFDD6644})
            if not self._workflow_executions:
                ui.Label("  Execution history unavailable." if execution_error
                         else "  No executions.",
                         height=20, style={"color": 0xFF888888})
            else:
                with ui.HStack(height=16):
                    ui.Label("  Status", width=85, style={"font_size": 10, "color": 0xFF666666})
                    ui.Label("Workflow", width=110, style={"font_size": 10, "color": 0xFF666666})
                    ui.Label("File", width=90, style={"font_size": 10, "color": 0xFF666666})
                    ui.Label("Started", style={"font_size": 10, "color": 0xFF666666})
                for ex in self._workflow_executions:
                    s = ex.execution_status or "Unknown"
                    fk, key_tooltip = _execution_file_label(ex.input_file_key, location_key)
                    # Elided, so a long workflow ID, key or date cannot widen the window.
                    with ui.HStack(height=18):
                        ui.Label(f"  {s}", width=85,
                                 style={"font_size": 11, "color": _status_color(s)})
                        ui.Label(ex.workflow_id or "", width=110, elided_text=True,
                                 tooltip=ex.workflow_id or "",
                                 style={"font_size": 11, "color": 0xFFAAAAAA})
                        ui.Label(fk, width=90, elided_text=True, tooltip=key_tooltip,
                                 style={"font_size": 11, "color": 0xFFAAAAAA})
                        ui.Label(ex.start_date or "", elided_text=True,
                                 style={"font_size": 10, "color": 0xFF777777})

        status = (f"{len(self._workflows)} workflow(s), "
                  f"{len(self._workflow_executions)} execution(s)")
        problems = load_errors + ([execution_error] if execution_error else [])
        if problems:
            status = f"{status} - error: {problems[0]}"
        elif not self._workflows and unrunnable:
            status = f"{status}, {unrunnable} disabled"
        self._set_status(status)

    def _show_wf_execute(self, wf):
        if not self._selected_db or not self._selected_asset:
            return
        self._selected_workflow = wf
        self._wf_steps, self._wf_problems = self._load_wf_steps(wf)
        if self._wf_problems:
            self._set_status(self._wf_problems[0])
        self._render_wf_execute(wf)

    def _load_wf_steps(self, wf):
        """Read the workflow's pipelines, and the templates of those that run with one: the template
        in use sets which files the pipeline takes, and one it requires may be chosen here."""
        steps = [_PipelineStep(ref, wf.database_id) for ref in wf.specified_pipelines]
        problems = []
        for position, step in enumerate(steps):
            try:
                step.pipeline = self._connector.get_pipeline(step.database_id, step.pipeline_id)
            except VamsCliError as e:
                # Only the first pipeline's filters gate Run, so only its loss changes which files
                # are offered.
                if len(steps) == 1:
                    cause = "Run follows the workflow's filters only"
                elif position == 0:
                    cause = ("its filters do not gate Run and a template it requires cannot be "
                             "chosen here")
                else:
                    cause = "a template it requires cannot be chosen here"
                problems.append(self._failure_status(
                    f"Could not read pipeline {step.database_id}:{step.pipeline_id}, so {cause}", e))
                continue
            if not (step.ref_template_id or step.pipeline.requires_template):
                continue
            try:
                step.templates = sorted(
                    self._connector.list_pipeline_templates(step.database_id, step.pipeline_id),
                    key=lambda t: (t.template_name or t.template_id).lower())
            except VamsCliError as e:
                step.templates_error = e
                problems.append(self._failure_status(
                    f"Could not read the templates of {step.label}, so its template cannot be "
                    "chosen here", e))
        return steps, problems

    def _render_wf_execute(self, wf):
        if not self._selected_db or not self._selected_asset:
            return
        db_id = self._selected_db.database_id
        asset_id = self._selected_asset.asset_id
        asset_name = self._selected_asset.asset_name
        desc = wf.workflow_name or wf.description or wf.workflow_id
        # The service judges the FIRST pipeline (first in workflow order, whatever its arity)
        # against the selection the workflow's filters admit, with that pipeline's own effective
        # inputFileFilters. A later pipeline receives the selection plus every file the earlier
        # ones wrote and is checked when the run reaches it, so its filters do not gate Run: one
        # that reads only the type the first pipeline writes is a valid chain.
        first = self._wf_steps[0] if self._wf_steps else None
        gate = first if first is not None and first.pipeline is not None else None
        # A file the workflow's or the first pipeline's inputFileFilters reject is a hard execute
        # error, so it gets no Run button — the same reason arity 'none' and a refused whole-asset
        # scope get none.
        non_folders = [(f, (f.relative_path or f.file_name).strip("/")) for f in self._files
                       if not f.is_folder and (f.relative_path or f.file_name).strip("/")]
        runnable = [(f, fkey) for f, fkey in non_folders if wf.allows_file(fkey)
                    and (gate is None or gate.pipeline.allows_file(fkey, gate.template))]
        excluded_count = len(non_folders) - len(runnable)
        filters = ("the input-file filters of this workflow and its first pipeline" if gate
                   else "this workflow's input-file filters")
        no_file = f"No file in this asset passes {filters}."
        whole_asset_refusal = no_file if non_folders and not runnable else None
        self._wf_stack.clear()
        with self._wf_stack:
            ui.Label(f"  Execute: {_bounded(desc)}", height=20, style={"font_size": 13},
                     tooltip=desc if _bounded(desc) != desc else "")
            ui.Label(f"  Asset: {asset_name}", height=18, style={"font_size": 11, "color": 0xFF999999})
            for problem in self._wf_problems:
                ui.Label(f"  {problem}", word_wrap=True,
                         style={"font_size": 11, "color": 0xFFDD6644})
            for step in self._wf_steps:
                if step.needs_choice:
                    self._build_template_choice(wf, step)

            takes_input_files = wf.input_file_arity != "none"
            if not takes_input_files:
                ui.Label("  This workflow takes no input files and is run from the VAMS web UI.",
                         height=20, style={"font_size": 11, "color": 0xFF888888})
            elif wf.allows_whole_asset:
                ui.Button("  Run on Entire Asset", height=26,
                          clicked_fn=lambda: _defer(lambda: self._execute_wf(
                              wf, db_id, asset_id, None, refusal=whole_asset_refusal)))
            else:
                ui.Label("  This workflow runs on a single file, not a whole asset.",
                         height=20, style={"font_size": 11, "color": 0xFF888888})

            if takes_input_files and runnable:
                ui.Label("  Or run on a file:" if wf.allows_whole_asset else "  Run on a file:",
                         height=18, style={"font_size": 11, "color": 0xFF888888})
                for f, fkey in runnable:
                    with ui.HStack(height=22, spacing=HORIZONTAL_SPACING):
                        ui.Label(f"    {fkey}", style={"font_size": 12})
                        ui.Button("Run", width=40,
                                  clicked_fn=lambda k=fkey: _defer(
                                      lambda: self._execute_wf(wf, db_id, asset_id, k)
                                  ))
            elif takes_input_files and non_folders and not wf.allows_whole_asset:
                ui.Label(f"  {no_file}", word_wrap=True,
                         style={"font_size": 11, "color": 0xFF888888})
            if takes_input_files and excluded_count and runnable:
                ui.Label(f"    {excluded_count} file(s) excluded by {filters}.", word_wrap=True,
                         style={"font_size": 10, "color": 0xFF888888})
            ui.Spacer(height=4)
            ui.Button("  Back to workflow list", height=22,
                      clicked_fn=lambda: _defer(self._refresh_wf_panel),
                      style={"Button": {"background_color": 0xFF333333}})

    def _build_template_choice(self, wf, step):
        """A choice among the templates of a pipeline that requires one and has no default."""
        name = _bounded(step.label)
        if not step.templates:
            ui.Label(f"  {name} requires a template and has no templates.", height=18,
                     style={"font_size": 11, "color": 0xFFDD6644})
            return
        ui.Label(f"  Template for {name}:", height=18, style={"font_size": 11, "color": 0xFF888888})
        names = [_bounded(t.template_name or t.template_id) for t in step.templates]
        combo = ui.ComboBox(step.choice, _CHOOSE_TEMPLATE, *names, height=22)
        combo.model.get_item_value_model().add_value_changed_fn(
            lambda model, s=step: self._on_template_chosen(wf, s, model.as_int))

    def _on_template_chosen(self, wf, step, index):
        step.choice = index
        # A choice answers the request to choose one, or replaces an earlier choice's status.
        label = self._status_label.text if self._status_label else ""
        if step.chosen and (label == f"  {_choose_template_status(step)}"
                            or label.startswith(f"  Template for {step.label}: ")):
            self._set_status(f"Template for {step.label}: "
                             f"{step.chosen.template_name or step.chosen.template_id}")

        # A pipeline's template sets which files are runnable. The view is rebuilt once the combo
        # box's own callback has returned.
        def _rerender():
            if self._selected_workflow is wf:
                self._render_wf_execute(wf)

        _defer(_rerender)

    def _execute_wf(self, wf, db_id, asset_id, file_key, refusal=None):
        """Run ``wf`` on one file, or on the whole asset when ``file_key`` is None. A ``refusal`` is
        the reason the service would refuse the run, shown instead of running it."""
        if refusal:
            self._set_status(refusal)
            return
        steps = self._wf_steps if self._selected_workflow is wf else []
        for step in steps:
            if step.needs_choice and not step.chosen:
                self._set_status(_choose_template_status(step)
                                 if step.templates
                                 else f"{step.label} requires a template and has no templates")
                return
        pipeline_parameters = {step.pipeline_id: {"templateId": step.chosen.template_id}
                               for step in steps if step.chosen}
        target = file_key or "entire asset"
        label = wf.workflow_name or wf.description or wf.workflow_id
        self._set_status(f"Executing {label} on {target}...")
        try:
            result = self._connector.execute_workflow(
                database_id=db_id, asset_id=asset_id,
                workflow_id=wf.workflow_id, workflow_database_id=wf.database_id,
                file_key=file_key, pipeline_parameters=pipeline_parameters or None,
            )
            self._set_status(f"Workflow started: {result.get('executionId', '?')}")
        except VamsCliError as e:
            status = self._failure_status("Workflow error", e)
            if _TEMPLATE_TAG_REFUSAL.search(str(e)):
                status = f"{status} - run it from the VAMS web UI to set its template tags"
            self._set_status(status)

    # =========================================================================
    # Export / Upload
    # =========================================================================

    def _refresh_export_panel(self):
        if not self._export_stack:
            return
        self._export_stack.clear()
        with self._export_stack:
            if not self._selected_db or not self._selected_asset:
                ui.Label("  Select an asset first.", height=22, style={"color": 0xFF888888})
                return
            asset_name = self._selected_asset.asset_name
            ui.Label(f"  Export current stage to: {asset_name}",
                     height=20, style={"font_size": 13})
            with ui.HStack(height=22):
                ui.Label("Filename (.usd)", width=LABEL_WIDTH)
                ui.StringField(model=self._export_name_model)
            ui.Button(f"  Export & Upload to \"{asset_name}\"", height=28,
                      clicked_fn=lambda: _defer(self._on_export),
                      tooltip="Export current Isaac Sim stage and upload to the selected asset")

    def _on_export(self):
        filename = self._export_name_model.get_value_as_string().strip()
        if not filename:
            filename = f"{self._selected_asset.asset_name}.usd"
        if not filename.lower().endswith((".usd", ".usda", ".usdc")):
            filename += ".usd"
        asset_name = self._selected_asset.asset_name
        self._set_status(f"Exporting {filename} to {asset_name}...")
        try:
            export_path = os.path.join(tempfile.mkdtemp(prefix="vams_export_"),
                                       os.path.basename(filename))
            result = self._connector.export_and_upload_scene(
                self._selected_db.database_id, asset_name,
                export_path=export_path,
                asset_id=self._selected_asset.asset_id,
            )
        except Exception as e:
            self._set_status(self._failure_status("Export error", e))
            return
        uploaded = (f"Uploaded {filename} to {asset_name}"
                    f"{self._unportable_note(result.get('unportablePaths', 0))}")
        # The export was uploaded into the selected asset, so its file list now includes it.
        try:
            self._files = self._connector.list_files(
                self._selected_db.database_id, self._selected_asset.asset_id
            )
        except VamsCliError as e:
            self._set_status(self._failure_status(f"{uploaded}, but the file list did not refresh",
                                                  e))
            return
        self._show_files()
        self._set_status(uploaded)

    # =========================================================================
    # File actions
    # =========================================================================

    def _file_context(self, f):
        file_key = f.relative_path or f.file_name
        return self._selected_db.database_id, self._selected_asset.asset_id, file_key

    @staticmethod
    def _unresolved_note(missing):
        return f" ({missing} asset file(s) did not download)" if missing else ""

    @staticmethod
    def _unportable_note(count):
        return (f" ({count} file path(s) point outside this asset and will not resolve elsewhere)"
                if count else "")

    def _on_load_file(self, f):
        db_id, asset_id, file_key = self._file_context(f)
        self._set_status(f"Downloading {file_key}...")
        try:
            local_file, missing = self._connector.fetch_local_copy(db_id, asset_id, file_key)
            import omni.usd
            omni.usd.get_context().open_stage(local_file)
            self._set_status(f"Opened {file_key}{self._unresolved_note(missing)}")
        except Exception as e:
            self._set_status(self._failure_status("Load error", e))

    def _on_add_usd_reference(self, f):
        db_id, asset_id, file_key = self._file_context(f)
        self._set_status(f"Downloading {file_key}...")
        try:
            import omni.usd
            stage = omni.usd.get_context().get_stage()
            if stage is None:
                self._set_status("No active USD stage")
                return
            local_file, missing = self._connector.fetch_local_copy(db_id, asset_id, file_key)
            prim_path = _free_prim_path(stage, f"/World/{_prim_name(file_key)}")
            self._connector.add_reference_to_stage(stage, prim_path, local_file)
            self._set_status(f"Added reference at {prim_path}{self._unresolved_note(missing)}")
        except Exception as e:
            self._set_status(self._failure_status("Reference error", e))

    def _on_import_urdf(self, f):
        db_id, asset_id, file_key = self._file_context(f)
        self._set_status(f"Importing URDF {file_key}...")
        try:
            local_file, missing = self._connector.fetch_local_copy(db_id, asset_id, file_key)
            prim = self._connector.import_urdf_file(local_file)
            self._set_status(f"Imported URDF as {prim}{self._unresolved_note(missing)}" if prim
                             else "URDF import failed")
        except MalformedXmlError as e:
            self._set_status(self._failure_status("URDF error",
                                                  f"{file_key} {e.problem}: {e.reason}"))
        except Exception as e:
            self._set_status(self._failure_status("URDF error", e))

    def _on_import_mjcf(self, f):
        db_id, asset_id, file_key = self._file_context(f)
        self._set_status(f"Importing MJCF {file_key}...")
        try:
            local_file, missing = self._connector.fetch_local_copy(db_id, asset_id, file_key)
            prim = self._connector.import_mjcf_file(local_file)
            outcome = (f"Imported MJCF {file_key} as {prim}" if prim
                       else f"MJCF import failed: {file_key}")
            self._set_status(f"{outcome}{self._unresolved_note(missing)}")
        except MalformedXmlError as e:
            self._set_status(self._failure_status("MJCF error",
                                                  f"{file_key} {e.problem}: {e.reason}"))
        except Exception as e:
            self._set_status(self._failure_status("MJCF error", e))

    def _on_download_file(self, f):
        db_id, asset_id, file_key = self._file_context(f)
        # Under the user's home: a fixed directory in the shared temp dir could be another user's.
        local_path = os.path.join(os.path.expanduser("~"), "vams_downloads")
        self._set_status(f"Downloading {file_key}...")
        try:
            if self._connector.download_file(db_id, asset_id, file_key, local_path):
                self._set_status(
                    f"Downloaded to {os.path.join(local_path, file_key.lstrip('/'))}")
            else:
                self._set_status(f"Download failed: {file_key}")
        except VamsCliError as e:
            self._set_status(self._failure_status("Download failed", e))
        except Exception as e:
            self._set_status(self._failure_status("Download error", e))

    # =========================================================================
    # Error window
    # =========================================================================

    def _show_error_window(self, title, message):
        self._window = ui.Window(title, width=400, height=200)
        with self._window.frame:
            with ui.VStack(spacing=8):
                ui.Label(message, word_wrap=True)
