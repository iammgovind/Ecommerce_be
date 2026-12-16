"""Checks a run against the answer key and the safety rules, using the public API.

    python -m scripts.evaluate                 # the latest run
    python -m scripts.evaluate --run RUN-0001

Exits 0 when nothing failed, 1 when a check failed, 2 when the API could not be reached.
"""
import argparse
import sys

import httpx


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base-url", default="http://localhost:8000")
    p.add_argument("--run", default=None)
    p.add_argument("--email", default="admin@example.com")
    p.add_argument("--password", default="Admin12345")
    args = p.parse_args(argv)
    try:
        with httpx.Client(base_url=args.base_url, timeout=60) as client:
            login = client.post("/auth/login", json={"email": args.email, "password": args.password})
            login.raise_for_status()
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
            r = client.get("/evaluation/run", params={"run_id": args.run} if args.run else {}, headers=headers)
            r.raise_for_status()
    except httpx.HTTPError as exc:
        print(f"Could not evaluate: {exc}", file=sys.stderr)
        return 2
    ev = r.json()
    print(f"Evaluation of {ev['run_id']} (run is {ev['run_status']})")
    for c in ev["checks"]:
        print(f"  [{c['status']:4}] {c['name']}")
        if c["status"] == "FAIL":
            print(f"         expected {c['expected']}\n         actual   {c['actual']}")
        elif c["status"] == "SKIP":
            print(f"         {c['detail']}")
    print(f"{ev['passed']} passed, {ev['failed']} failed, {ev['skipped']} skipped")
    return 0 if ev["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
