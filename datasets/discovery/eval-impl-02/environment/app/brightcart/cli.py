"""python -m brightcart.cli --customer CU-2031 "Where is my order?\""""

import argparse
import json

from brightcart.handler import handle


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("request")
    parser.add_argument("--customer", required=True)
    parser.add_argument("--model", default=None)
    args = parser.parse_args()
    print(json.dumps(handle(args.request, args.customer, args.model), indent=2))


if __name__ == "__main__":
    main()
