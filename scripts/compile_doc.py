"""Create a draft policy from a vendor document, using the real database in .env.

Usage:
    python scripts/compile_doc.py --slug resend --base-url https://api.resend.com \
        --file vendor_docs/resend-terms.pdf [--criticality critical]
    python scripts/compile_doc.py --slug geoapify --base-url https://api.geoapify.com \
        --url https://www.geoapify.com/terms-and-conditions

Reads settings (including the Groq key) from the gitignored .env. Uses one Groq request. The
draft then waits in the review queue; approve it through the API or the console. Nothing here
prints a secret.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


def main() -> None:
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app

    ap = argparse.ArgumentParser()
    ap.add_argument("--slug", required=True)
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--criticality", default="standard",
                    choices=["critical", "standard", "optional"])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--file")
    src.add_argument("--url")
    args = ap.parse_args()

    settings = Settings()  # type: ignore[call-arg]
    headers = {"authorization": f"Bearer {settings.admin_token.get_secret_value()}",
               "x-lg-actor": "compile_doc"}
    with TestClient(create_app(settings)) as client:
        if args.file:
            path = Path(args.file)
            data = path.read_bytes()
            query = {"vendor_slug": args.slug, "base_url": args.base_url,
                     "criticality": args.criticality}
            if path.suffix.lower() == ".pdf":
                r = client.post("/api/licenses/compile-pdf", params=query, content=data,
                                headers={**headers, "content-type": "application/pdf"})
            else:
                r = client.post("/api/licenses/compile", headers=headers, json={
                    **query, "source_text": data.decode("utf-8", errors="replace")})
        else:
            r = client.post("/api/licenses/compile", headers=headers, json={
                "vendor_slug": args.slug, "base_url": args.base_url, "source_url": args.url,
                "criticality": args.criticality})
        if r.status_code != 201:
            sys.exit(f"compile failed: {r.json().get('error')}")
        view = r.json()
        print(f"draft #{view['id']} for {view['vendor']} v{view['version']} "
              f"({view['archetype']}), status {view['status']}")
        for path, f in sorted(view["fields"].items()):
            if f["source"] == "llm":
                where = f" p.{f['page']}" if f.get("page") else ""
                print(f"  {path} = {f['value']!r} (confidence {f['confidence']}{where})")
        print("needs confirmation:", ", ".join(view["low_confidence_unconfirmed"]) or "nothing")
        for i in view["issues"]:
            print(f"  [{i['severity']}] {i['code']} {i['message']}")


if __name__ == "__main__":
    main()
