"""The bucket registration routes' fixed refusal texts, as the backend answers them
(backend/backend/handlers/buckets/bucketService.py). The CLI tests' fake API reads them from here and
nowhere else; backend/tests/handlers/buckets/test_cli_refusal_fragments.py fails when one of them differs
from the backend's message, or when a hint fragment of vamscli/constants.py is not in its message."""

# Each name is the backend constant's name.
MSG_NOT_FOUND = "Bucket not found"
MSG_ALREADY_REGISTERED = "This bucket and prefix are already registered"
MSG_NOT_VALIDATED = ("Validate this registration and pass every check for its current settings (within "
                     "24 hours) before enabling it")
MSG_DELETE_ACTIVE = "Disable this registration before deleting it"
MSG_STATIC = "This bucket and prefix are defined in the deployment configuration and cannot be changed here"
MSG_VALIDATION_RUNNING = "A validation of this registration is already running"
MSG_ENABLE_VALIDATION_RUNNING = ("A validation of this registration is running; wait for it to finish, then "
                                 "enable it if every check passed")

BACKEND_MESSAGES = {
    "MSG_NOT_FOUND": MSG_NOT_FOUND,
    "MSG_ALREADY_REGISTERED": MSG_ALREADY_REGISTERED,
    "MSG_NOT_VALIDATED": MSG_NOT_VALIDATED,
    "MSG_DELETE_ACTIVE": MSG_DELETE_ACTIVE,
    "MSG_STATIC": MSG_STATIC,
    "MSG_VALIDATION_RUNNING": MSG_VALIDATION_RUNNING,
    "MSG_ENABLE_VALIDATION_RUNNING": MSG_ENABLE_VALIDATION_RUNNING,
}
