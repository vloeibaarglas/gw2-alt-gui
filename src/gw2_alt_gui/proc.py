"""Subprocess wrappers: the only place subprocess calls go through,
so DEBUG logging of every external command lives in one place."""
import subprocess

from .constants import DEBUG


def log_cmd(cmd):
    if DEBUG:
        print(f"DEBUG: Executing {cmd}")

def run_cmd(cmd, **kwargs):
    log_cmd(cmd)
    return subprocess.run(cmd, **kwargs)

def check_output_cmd(cmd, **kwargs):
    log_cmd(cmd)
    return subprocess.check_output(cmd, **kwargs)

def check_call_cmd(cmd, **kwargs):
    log_cmd(cmd)
    return subprocess.check_call(cmd, **kwargs)

def popen_cmd(cmd, **kwargs):
    log_cmd(cmd)
    return subprocess.Popen(cmd, **kwargs)
