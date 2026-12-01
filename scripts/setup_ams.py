#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Interactive setup helper for AMS Localization.

Creates ~/.ams/api_keys.json (or the path in ams_config.json -> api_keys_file)
matching api_keys.example.json without storing any secrets inside the skill folder,
then runs doctor / self_test.
"""
import argparse
import json
import os
import subprocess
import sys

SKILL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(SKILL_ROOT, "ams_config.json")


def load_config():
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8-sig") as f:
            return json.load(f)
    return {}


def main():
    ap = argparse.ArgumentParser(description="Interactive setup for AMS Localization API keys and checks")
    ap.add_argument("--skip-test", action="store_true", help="Do not run self_test.py after saving")
    args = ap.parse_args()

    cfg = load_config()
    keys_rel = cfg.get("api_keys_file") or "~/.ams/api_keys.json"
    keys_path = os.path.expanduser(keys_rel)

    existing = {}
    if os.path.exists(keys_path):
        try:
            with open(keys_path, encoding="utf-8-sig") as f:
                existing = json.load(f)
        except Exception:
            existing = {}

    services = existing.get("services") if isinstance(existing.get("services"), dict) else {}
    prompts = [
        ("subdl", "SubDL API Key (for fetching subtitles)"),
        ("subsource", "SubSource API Key (for fetching subtitles)"),
        ("tmdb", "TMDB API Key (for movie/series cast & genres)"),
    ]

    print("=== AMS Localization Setup ===")
    print(f"Keys will be saved outside the skill folder at:\n  {keys_path}\n")
    print("All keys are optional. Press Enter to keep existing value or skip.\n")

    for k, label in prompts:
        entry = services.get(k) if isinstance(services.get(k), dict) else {}
        cur = entry.get("api_key", "")
        hint = " [already set]" if cur else ""
        val = input(f"{label}{hint}: ").strip()
        if val:
            entry["api_key"] = val
        elif "api_key" not in entry:
            entry["api_key"] = ""
        if k == "tmdb" and "bearer_token" not in entry:
            entry["bearer_token"] = ""
        services[k] = entry

    updated = dict(existing)
    updated["services"] = services

    os.makedirs(os.path.dirname(keys_path), exist_ok=True)
    with open(keys_path, "w", encoding="utf-8") as f:
        json.dump(updated, f, ensure_ascii=False, indent=2)
    print(f"\nSaved: {keys_path}")

    if not args.skip_test:
        print("\nRunning doctor & self_test...")
        ams_run = os.path.join(SKILL_ROOT, "scripts", "ams_run.py")
        self_test = os.path.join(SKILL_ROOT, "scripts", "self_test.py")
        if os.path.exists(ams_run):
            subprocess.run([sys.executable, ams_run, "doctor"])
        if os.path.exists(self_test):
            subprocess.run([sys.executable, self_test])


if __name__ == "__main__":
    main()
