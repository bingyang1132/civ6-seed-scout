"""Compare a collect.py capture directory with a session.py output directory.

    python mapgen\\capture\\compare_capture.py <captures\\name> <out\\run_dir> [--max 10] [--json report.json]

Prints the first diverging stage and the mismatch count per stage (see compare_with_game.py for the stages).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import compare_with_game  # noqa: E402

if __name__ == "__main__":
    compare_with_game.main(require_capture=True)
