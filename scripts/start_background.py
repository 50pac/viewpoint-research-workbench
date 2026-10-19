"""Compatibility entry point for the Windows-managed local workbench."""

from workbench_service import main

if __name__ == "__main__":
    raise SystemExit(main())
