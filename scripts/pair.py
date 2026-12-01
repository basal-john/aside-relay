"""Print a one-use Aside Relay pairing link for the owner's phone."""
import http.client
import json
import re
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config


def main() -> int:
    """Request a code directly from the local relay and optionally render its QR."""
    connection = http.client.HTTPConnection("127.0.0.1", config.PORT, timeout=10)
    try:
        connection.request("POST", "/api/pair/start", headers={"Authorization": f"Bearer {config.BEARER}"})
        response = connection.getresponse()
        if response.status != 200:
            print(f"Pairing request failed (HTTP {response.status}).", file=sys.stderr)
            return 1
        code = json.load(response)["code"]
        if not isinstance(code, str) or not re.fullmatch(r"[2-9A-HJ-NP-Z]{4}-[2-9A-HJ-NP-Z]{4}", code):
            raise ValueError
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        print("Could not obtain a pairing code from the local relay.", file=sys.stderr)
        return 1
    finally:
        connection.close()
    link = f"asiderelay://pair?code={code}"
    print(code, link, sep="\n")
    try:
        import qrcode
    except ImportError:
        return 0
    qr = qrcode.QRCode()
    qr.add_data(link)
    qr.print_ascii(tty=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
