import os
import pwd


def current_os_user() -> str:
    """Name the user running this process. Environment variables could lie about it."""
    uid = os.getuid()
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return f"uid:{uid}"
