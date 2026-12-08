import json
from pathlib import Path
from app import extract
ROOT = Path(__file__).parent

def grade(output, expected):
    return output == expected

def run_checks():
    results = []
    for case in json.loads((ROOT / "cases.json").read_text()):
        output = extract(case["text"])
        results.append({"case_id":case["id"], "output":output, "passed":grade(output, case["expected"])})
    return results

if __name__ == "__main__":
    Path("results.json").write_text(json.dumps(run_checks(), indent=2))
