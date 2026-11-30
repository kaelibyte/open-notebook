"""Standard-library HTTP reachability probe for a container network namespace."""

import json
import sys
import urllib.error
import urllib.request


def probe(url: str) -> dict:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=2) as response:
            response.read(1)
            return {"url": url, "reachable": True, "status": response.status}
    except urllib.error.HTTPError as error:
        return {"url": url, "reachable": True, "status": error.code}
    except Exception as error:
        return {"url": url, "reachable": False, "error": type(error).__name__}


def main() -> None:
    approved = [item for item in sys.argv[1].split(",") if item]
    denied = [item for item in sys.argv[2].split(",") if item]
    print(
        json.dumps(
            {
                "approved": [probe(url) for url in approved],
                "denied": [probe(url) for url in denied],
            }
        )
    )


if __name__ == "__main__":
    main()
