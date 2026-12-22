"""Address, identity and file checks shared by the desktop app and CLI."""

import os
import re
import stat

import RNS

from akita_zmodem_helpers import AKITA_APP_NAME

SERVICE = "transfer_server"
DEFAULT_IDENTITY = "~/.akita_zmodem_id.key"
DEFAULT_DIRECTORY = "~/akita_received_files"
ADDRESS_LENGTH = RNS.Reticulum.TRUNCATED_HASHLENGTH // 4
MAX_FILE_SIZE = (1 << 32) - 1  # ZDATA offsets and ZEOF are unsigned 32-bit values.


def normalize_address(value):
    """Accept the plain address and Reticulum's <prettyhexrep> format."""
    value = value.strip()
    if value.startswith("<") and value.endswith(">"):
        value = value[1:-1]
    if len(value) != ADDRESS_LENGTH or not re.fullmatch("[0-9a-fA-F]+", value):
        raise ValueError(f"Enter the receiver’s {ADDRESS_LENGTH}-character hexadecimal address.")
    return value.lower()


def service_hash(identity):
    return RNS.Destination.hash(identity, AKITA_APP_NAME, SERVICE)


def load_identity(path):
    """Keep a stable identity. Never replace an unreadable key with a new one."""
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.lexists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        identity = RNS.Identity()
        with open(path, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as key:
            key.write(identity.get_private_key())
        return identity
    if not os.path.isfile(path):
        raise ValueError(f"Choose a regular file for your Reticulum identity.\n{path}")
    identity = RNS.Identity.from_file(path)
    if identity is None:
        raise ValueError(f"Could not load the Reticulum identity at {path}.")
    return identity


def validate_filename(name):
    """Reject names that can alias transfer state or a different local file."""
    if (
        name in ("", ".", "..")
        or any(ord(c) < 32 for c in name)
        or "\\" in name
        or "/" in name
        or os.path.splitdrive(name)[0]
        or (os.name == "nt" and (":" in name or name.rstrip(" .") != name))
    ):
        raise ValueError("The filename contains unsupported characters.")
    if name.lower().endswith((".checkpoint", ".akita-part")):
        raise ValueError("Rename the file first. Akita reserves .checkpoint and .akita-part for transfers.")


def check_source(path):
    info = os.stat(path)
    if not stat.S_ISREG(info.st_mode) or not os.access(path, os.R_OK):
        raise ValueError("Choose a readable file.")
    validate_filename(os.path.basename(path))
    if info.st_size > MAX_FILE_SIZE:
        raise ValueError("Choose a file smaller than 4 GiB. Larger offsets cannot fit in Zmodem frames.")
    if info.st_mtime < 0:
        raise ValueError("The file modification date must be in 1970 or later.")
    return info
