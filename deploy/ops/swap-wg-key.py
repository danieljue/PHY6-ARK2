
import logging
#!/usr/bin/env python3
"""Swap the WireGuard private key in the TA stack .env, atomically and with a backup.

Usage: swap-wg-key.py <env-path> <keyfile>
Never prints key material - only presence, length and sha256 prefix.
"""
import hashlib
import os
import shutil
import sys
import time

logger = logging.getLogger(__name__)

env_path, keyfile = sys.argv[1], sys.argv[2]
new_key = open(keyfile, encoding="utf-8").read().strip()

if len(new_key) != 44:
    logger.warning(f"REFUSING: key length {len(new_key)}, expected 44")
    sys.exit(1)

lines = open(env_path, encoding="utf-8").read().splitlines(keepends=True)
out, replaced = [], 0
for line in lines:
    if line.startswith("WIREGUARD_PRIVATE_KEY="):
        out.append(f"WIREGUARD_PRIVATE_KEY={new_key}\n")
        replaced += 1
    else:
        out.append(line)

if replaced != 1:
    logger.warning(f"REFUSING: expected exactly 1 key line, found {replaced}")
    sys.exit(1)

backup = f"{env_path}.bak-phy6-key-{time.strftime('%Y%m%d%H%M%S')}"
shutil.copy2(env_path, backup)
os.chmod(backup, 0o600)

tmp = env_path + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    fh.writelines(out)
os.chmod(tmp, 0o600)
os.replace(tmp, env_path)

logger.info("swapped: 1 line")
logger.info("backup :", backup)
logger.info("new sha:", hashlib.sha256(new_key.encode()).hexdigest()[:12], "len:", len(new_key))
