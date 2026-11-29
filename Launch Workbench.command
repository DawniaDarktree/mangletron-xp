#!/bin/bash
cd "$(dirname "$0")"
/usr/bin/python3 -m romrot bench "$@"
