"""FOR THE SELLER ONLY. Do not give this file or license_private.pem to customers.

  python license_tool.py init                                  (once)
  python license_tool.py make XXXX-XXXX-XXXX-XXXX "Shop name" --days 365
  python license_tool.py make XXXX-XXXX-XXXX-XXXX "Shop name" --until 2027-03-31
  python license_tool.py make XXXX-XXXX-XXXX-XXXX "Shop name" --lifetime
  python license_tool.py id                                    (this computer's ID)
"""
import argparse
import base64
import json
import re
from datetime import date, timedelta
from pathlib import Path

from cryptography.hazmat.primitives import serialization as s
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

HERE = Path(__file__).resolve().parent
PRIVATE, APP = HERE / "license_private.pem", HERE / "license.py"


def init():
    if PRIVATE.exists():
        raise SystemExit("license_private.pem already exists. Not replacing it (old keys would stop working).")
    key = Ed25519PrivateKey.generate()
    public = base64.b64encode(key.public_key().public_bytes(s.Encoding.Raw, s.PublicFormat.Raw)).decode()
    source = APP.read_bytes()
    new, n = re.subn(rb'PUBLIC_KEY = "[^"]*"', f'PUBLIC_KEY = "{public}"'.encode(), source, count=1)
    if not n:
        raise SystemExit("PUBLIC_KEY line not found in license.py")
    PRIVATE.write_bytes(key.private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.NoEncryption()))
    APP.write_bytes(new)
    print("Done. BACK UP license_private.pem somewhere safe. Commit license.py, never the .pem file.")


def make(machine, name, expires):
    machine = machine.strip().upper()
    if not re.fullmatch(r"[0-9A-F]{4}(-[0-9A-F]{4}){3}", machine):
        raise SystemExit("Computer ID must look like 1A2B-3C4D-5E6F-7A8B")
    key = s.load_pem_private_key(PRIVATE.read_bytes(), None)
    payload = json.dumps({"machine": machine, "name": name, "expires": expires,
                          "issued": date.today().isoformat()}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(payload + key.sign(payload)).decode().rstrip("=")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("id")
    m = sub.add_parser("make")
    m.add_argument("machine")
    m.add_argument("name")
    g = m.add_mutually_exclusive_group(required=True)
    g.add_argument("--days", type=int)
    g.add_argument("--until", type=date.fromisoformat)
    g.add_argument("--lifetime", action="store_true")
    a = p.parse_args()
    if a.cmd == "init":
        init()
    elif a.cmd == "id":
        from license import machine_id
        print(machine_id())
    else:
        if not PRIVATE.exists():
            raise SystemExit("Run first:  python license_tool.py init")
        end = None if a.lifetime else (a.until or date.today() + timedelta(days=a.days)).isoformat()
        print(make(a.machine, a.name, end))
