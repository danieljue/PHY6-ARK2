"""
Loose collection of helper functions
- don't import AppConfig class here to avoid circular imports
"""

import json
import os
import random
import string
import subprocess
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

import shutil
import requests
from home.src.es.connect import IndexPaginate
from home.src.ta.settings import EnvironmentSettings


def ignore_filelist(filelist: list[str]) -> list[str]:
    """ignore temp files for os.listdir sanitizer"""
    to_ignore = [
        "@eaDir",
        "Icon\r\r",
        "Network Trash Folder",
        "Temporary Items",
    ]
    cleaned: list[str] = []
    for file_name in filelist:
        if file_name.startswith(".") or file_name in to_ignore:
            continue

        cleaned.append(file_name)

    return cleaned


def randomizor(length: int) -> str:
    """generate random alpha numeric string"""
    pool: str = string.digits + string.ascii_letters
    return "".join(random.choice(pool) for i in range(length))


def requests_headers() -> dict[str, str]:
    """build header with random user agent for requests outside of yt-dlp"""

    chrome_versions = (
        "90.0.4430.212",
        "90.0.4430.24",
        "90.0.4430.70",
        "90.0.4430.72",
        "90.0.4430.85",
        "90.0.4430.93",
        "91.0.4472.101",
        "91.0.4472.106",
        "91.0.4472.114",
        "91.0.4472.124",
        "91.0.4472.164",
        "91.0.4472.19",
        "91.0.4472.77",
        "92.0.4515.107",
        "92.0.4515.115",
        "92.0.4515.131",
        "92.0.4515.159",
        "92.0.4515.43",
        "93.0.4556.0",
        "93.0.4577.15",
        "93.0.4577.63",
        "93.0.4577.82",
        "94.0.4606.41",
        "94.0.4606.54",
        "94.0.4606.61",
        "94.0.4606.71",
        "94.0.4606.81",
        "94.0.4606.85",
        "95.0.4638.17",
        "95.0.4638.50",
        "95.0.4638.54",
        "95.0.4638.69",
        "95.0.4638.74",
        "96.0.4664.18",
        "96.0.4664.45",
        "96.0.4664.55",
        "96.0.4664.93",
        "97.0.4692.20",
    )
    template = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        + "AppleWebKit/537.36 (KHTML, like Gecko) "
        + f"Chrome/{random.choice(chrome_versions)} Safari/537.36"
    )

    return {"User-Agent": template}


def date_parser(timestamp: int | str) -> str:
    """return formatted date string"""
    if isinstance(timestamp, int):
        date_obj = datetime.fromtimestamp(timestamp)
    elif isinstance(timestamp, str):
        date_obj = datetime.strptime(timestamp, "%Y-%m-%d")
    else:
        raise TypeError(f"invalid timestamp: {timestamp}")

    return date_obj.date().isoformat()


def time_parser(timestamp: str) -> float:
    """return seconds from timestamp, false on empty"""
    if not timestamp:
        return False

    if timestamp.isnumeric():
        return int(timestamp)

    hours, minutes, seconds = timestamp.split(":", maxsplit=3)
    return int(hours) * 60 * 60 + int(minutes) * 60 + float(seconds)


def clear_dl_cache(cache_dir: str) -> int:
    """clear leftover files from dl cache"""
    print("clear download cache")
    download_cache_dir = os.path.join(cache_dir, "download")
    leftover_files = ignore_filelist(os.listdir(download_cache_dir))
    for cached in leftover_files:
        to_delete = os.path.join(download_cache_dir, cached)
        os.remove(to_delete)

    return len(leftover_files)

def check_nfs_rw_capabilities_simple(directory):
    """
    Check the read and write capabilities of a directory mounted via NFS.
    
    Args:
    - directory (str): The path to the directory to be checked.
    
    Returns:
    - read_capable (bool): True if the directory is readable, False otherwise.
    - write_capable (bool): True if the directory is writable, False otherwise.
    """
    # Check if the directory exists
    if not os.path.exists(directory):
        raise FileNotFoundError(f"Directory '{directory}' not found.")
    
    # Check if the directory is readable
    read_capable = os.access(directory, os.R_OK)
    
    # Create a test file to check if the directory is writable
    test_file = os.path.join(directory, "nfs_test_file.txt")
    try:
        with open(test_file, "w") as file:
            file.write("NFS test file.")
        
        # Check if the test file can be deleted
        os.remove(test_file)
        write_capable = True
        deletion_successful = True
    except Exception as e:
        write_capable = False
        deletion_successful = False
        error_message = str(e)
    
    # Verbose printing of results
    print(f"Directory '{directory}' read capability: {read_capable}")
    print(f"Directory '{directory}' write capability: {write_capable}")
    if not deletion_successful:
        print(f"Failed to delete test file: {error_message}")
    
    return read_capable, write_capable

def check_nfs_rw_capabilities(directory):
    """
    Check the read and write capabilities of a directory mounted via NFS.
    
    Args:
    - directory (str): The path to the directory to be checked.
    
    Returns:
    - read_capable (bool): True if the directory is readable, False otherwise.
    - write_capable (bool): True if the directory is writable, False otherwise.

    # Example usage:
    directory_path = "/path/to/nfs/mounted/directory"
    readable, writable = check_nfs_rw_capabilities(directory_path)

    """
    # Check if the directory exists
    if not os.path.exists(directory):
        raise FileNotFoundError(f"Directory '{directory}' not found.")
    
    # Check if the directory is readable
    read_capable = os.access(directory, os.R_OK)
    
    # Get directory statistics
    num_files = sum(1 for _ in os.scandir(directory) if _.is_file())
    total_size = sum(_.stat().st_size for _ in os.scandir(directory) if _.is_file())
    
    # Get owner and permissions
    owner = os.stat(directory).st_uid
    permissions = oct(os.stat(directory).st_mode & 0o777)
    
    # Create a test file to check if the directory is writable
    test_file = os.path.join(directory, "nfs_test_file.txt")
    try:
        with open(test_file, "w") as file:
            file.write("NFS test file.")
        
        # Check if the test file can be deleted
        os.remove(test_file)
        write_capable = True
        deletion_successful = True
    except Exception as e:
        write_capable = False
        deletion_successful = False
        error_message = str(e)
    
    # Verbose printing of results
    print(f"Directory '{directory}':")
    print(f"  Read capability: {read_capable}")
    print(f"  Write capability: {write_capable}")
    print(f"  Number of files: {num_files}")
    print(f"  Total size: {total_size} bytes")
    print(f"  Owner: {owner}")
    print(f"  Permissions: {permissions}")
    if not deletion_successful:
        print(f"  Failed to delete test file: {error_message}")
    
    return read_capable, write_capable



def test_read_random_jpg(directory):
    """
    Test the ability to read a random JPG file from a directory.
    
    Args:
    - directory (str): The path to the directory to be checked.
    
    Returns:
    - read_jpg_success (bool): True if a random JPG file could be read, False otherwise.
    """
    # Test reading a random JPG file from the directory
    jpg_files = [file for file in os.listdir(directory) if file.endswith(".jpg")]
    if jpg_files:
        random_jpg_file = random.choice(jpg_files)
        try:
            with open(os.path.join(directory, random_jpg_file), "rb") as jpg_file:
                jpg_file.read()
            read_jpg_success = True
        except Exception as e:
            read_jpg_success = False
            error_message_jpg = str(e)
    else:
        read_jpg_success = False
        error_message_jpg = "No JPG files found in the directory."
    
    # Verbose printing of results
    print(f"Reading random JPG file from '{directory}' successful: {read_jpg_success}")
    if not read_jpg_success:
        print(f"Error reading random JPG file: {error_message_jpg}")
    
    return read_jpg_success

def check_space_left(mount_point):
    """
    Check the amount of space left on a given mount point.
    
    Args:
    - mount_point (str): The path to the mount point to be checked.
    
    Returns:
    - space_left (int): The amount of space left in bytes.

    # Example usage:
    mount_point_path = "/path/to/nfs/mounted/directory"
    space_left = check_space_left(mount_point_path)

    # Convert bytes to gigabytes for readability
    space_left_gb = space_left / (1024 ** 3)

    print(f"Space left on '{mount_point_path}': {space_left_gb:.2f} GB")
    """
    # Get the disk usage statistics for the mount point
    usage = shutil.disk_usage(mount_point)
    
    # Retrieve the amount of space left in bytes
    space_left = usage.free
    
    return space_left





def get_mapping() -> dict:
    """read index_mapping.json and get expected mapping and settings"""
    with open("home/src/es/index_mapping.json", "r", encoding="utf-8") as f:
        index_config: dict = json.load(f).get("index_config")

    return index_config


def is_shorts(youtube_id: str) -> bool:
    """check if youtube_id is a shorts video, bot not it it's not a shorts"""
    shorts_url = f"https://www.youtube.com/shorts/{youtube_id}"
    cookies = {"SOCS": "CAI"}
    response = requests.head(
        shorts_url, cookies=cookies, headers=requests_headers(), timeout=10
    )

    return response.status_code == 200


def get_duration_sec(file_path: str) -> int:
    """get duration of media file from file path"""

    duration = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            file_path,
        ],
        capture_output=True,
        check=True,
    )
    duration_raw = duration.stdout.decode().strip()
    if duration_raw == "N/A":
        return 0

    duration_sec = int(float(duration_raw))
    return duration_sec


def get_duration_str(seconds: int) -> str:
    """Return a human-readable duration string from seconds."""
    if not seconds:
        return "NA"

    units = [("y", 31536000), ("d", 86400), ("h", 3600), ("m", 60), ("s", 1)]
    duration_parts = []

    for unit_label, unit_seconds in units:
        if seconds >= unit_seconds:
            unit_count, seconds = divmod(seconds, unit_seconds)
            duration_parts.append(f"{unit_count:02}{unit_label}")

    duration_parts[0] = duration_parts[0].lstrip("0")

    return " ".join(duration_parts)


def ta_host_parser(ta_host: str) -> tuple[list[str], list[str]]:
    """parse ta_host env var for ALLOWED_HOSTS and CSRF_TRUSTED_ORIGINS"""
    allowed_hosts: list[str] = [
        "localhost",
        "tubearchivist",
    ]
    csrf_trusted_origins: list[str] = [
        "http://localhost",
        "http://tubearchivist",
    ]
    for host in ta_host.split():
        host_clean = host.strip()
        if not host_clean.startswith("http"):
            host_clean = f"http://{host_clean}"

        parsed = urlparse(host_clean)
        allowed_hosts.append(f"{parsed.hostname}")
        # netloc keeps the port: Django compares the full Origin header,
        # including ":8000", so a hostname-only origin never matches and
        # every login POST fails CSRF with "Origin checking failed".
        csrf_trusted_origins.append(f"{parsed.scheme}://{parsed.netloc}")

    return allowed_hosts, csrf_trusted_origins


def get_stylesheets():
    """Get all valid stylesheets from /static/css"""
    app_root = EnvironmentSettings.APP_DIR
    stylesheets = os.listdir(os.path.join(app_root, "static/css"))
    stylesheets.remove("style.css")
    stylesheets.sort()
    stylesheets = list(filter(lambda x: x.endswith(".css"), stylesheets))
    return stylesheets


def check_stylesheet(stylesheet: str):
    """Check if a stylesheet exists. Return dark.css as a fallback"""
    if stylesheet in get_stylesheets():
        return stylesheet

    return "dark.css"


def is_missing(
    to_check: str | list[str],
    index_name: str = "ta_video,ta_download",
    on_key: str = "youtube_id",
) -> list[str]:
    """id or list of ids that are missing from index_name"""
    if isinstance(to_check, str):
        to_check = [to_check]

    data = {
        "query": {"terms": {on_key: to_check}},
        "_source": [on_key],
    }
    result = IndexPaginate(index_name, data=data).get_results()
    existing_ids = [i[on_key] for i in result]
    dl = [i for i in to_check if i not in existing_ids]

    return dl


def get_channel_overwrites() -> dict[str, dict[str, Any]]:
    """get overwrites indexed my channel_id"""
    data = {
        "query": {
            "bool": {"must": [{"exists": {"field": "channel_overwrites"}}]}
        },
        "_source": ["channel_id", "channel_overwrites"],
    }
    result = IndexPaginate("ta_channel", data).get_results()
    overwrites = {i["channel_id"]: i["channel_overwrites"] for i in result}

    return overwrites
