"""Retired V1 handoff; use the explicit V2 run scripts."""


def main() -> None:
    """Prevent legacy frozen requests from being recreated under V2 code."""
    raise SystemExit("V1 handoff retired. Use scripts/adaptive-short-v2-probe.ps1.")


if __name__ == "__main__":
    main()
