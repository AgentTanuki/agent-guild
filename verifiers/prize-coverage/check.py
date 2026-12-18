"""Read one bounded request on stdin. Never connect, sign or move money."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
import agentguild_prize_coverage as ag


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--case-sha256", required=True)
    parser.add_argument("--height", type=int, required=True)
    parser.add_argument("--block-hash", required=True)
    parser.add_argument("--readers", nargs=2, required=True)
    args = parser.parse_args()
    result = ag.check(sys.stdin.buffer.read(ag.MAX_BYTES + 1), expected_case=args.case_sha256,
                      height=args.height, block_hash=args.block_hash, readers=args.readers)
    print(ag.encode(result).decode("ascii"))
    return 0 if "gap_together" in result else 2


if __name__ == "__main__":
    raise SystemExit(main())
