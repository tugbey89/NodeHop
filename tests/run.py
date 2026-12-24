#!/usr/bin/env python3
"""Runs one test file:  python tests/run.py tests/test_x.py

The process ends as soon as the results are known. On macOS, QtWebEngine crashes while Python
shuts down after a test run, which would turn passed tests into a failure.
"""
import faulthandler
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

faulthandler.enable()  # a crash inside Qt shows where it happened
name = os.path.splitext(os.path.basename(sys.argv[1]))[0]
options = {"durations": 5} if sys.version_info >= (3, 12) else {}  # the slowest tests
runner = unittest.TextTestRunner(**options)
result = runner.run(unittest.defaultTestLoader.loadTestsFromName("tests." + name))
sys.stdout.flush()
sys.stderr.flush()
os._exit(0 if result.wasSuccessful() and result.testsRun else 1)
