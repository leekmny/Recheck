"""Windows Credential Manager. Each key is bound to an exact provider URL."""

import hashlib


def _target(url: str) -> str:
    return "Recheck/Ollama/" + hashlib.sha256(url.encode("utf8")).hexdigest()


def save_key(url: str, value: str):
    import win32cred

    win32cred.CredWrite(
        {
            "Type": win32cred.CRED_TYPE_GENERIC,
            "TargetName": _target(url),
            "UserName": "Recheck",
            "CredentialBlob": value,
            "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE,
        }
    )


def get_key(url: str):
    import pywintypes
    import win32cred

    try:
        blob = win32cred.CredRead(_target(url), win32cred.CRED_TYPE_GENERIC)[
            "CredentialBlob"
        ]
        return blob.decode("utf-16-le")
    except pywintypes.error as exc:
        if exc.winerror == 1168:
            return None
        raise


def delete_key(url: str):
    import win32cred

    if get_key(url) is not None:
        win32cred.CredDelete(_target(url), win32cred.CRED_TYPE_GENERIC)
