#!/usr/bin/env python3
"""Entrypoint for Studio Vault desktop application."""

from __future__ import annotations

import sys


def main() -> int:
    from studio_vault.app import run_app

    return run_app(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
