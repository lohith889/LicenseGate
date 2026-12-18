"""Render new SARIF findings as GitHub Actions annotations."""
import json
import sys
from pathlib import Path
from urllib.parse import unquote


def escape(value: str) -> str:
    return (value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            .replace(":", "%3A").replace(",", "%2C"))


def annotations(path: Path) -> list[str]:
    lines = []
    for item in json.loads(path.read_bytes())["runs"][0]["results"]:
        if item["baselineState"] != "new":
            continue
        location = item["locations"][0]["physicalLocation"]
        file = escape(unquote(location["artifactLocation"]["uri"]))
        line = int(location["region"]["startLine"])
        level = {"error": "error", "warning": "warning", "note": "notice"}[item["level"]]
        rule = escape(item["ruleId"])
        lines.append(f"::{level} file=candidate/{file},line={line}::LicenseGate {rule}")
    return lines


if __name__ == "__main__":
    for annotation in annotations(Path(sys.argv[1])):
        print(annotation)
