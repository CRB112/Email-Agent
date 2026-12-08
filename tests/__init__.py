"""Offline tests and mailbox simulation tools.

Importing this package isolates every test from the real user profile: settings
and remembered logins go to a throwaway directory, and the system keyring is
replaced by keyring's always-failing backend so nothing is read or written there.
"""
import atexit
import os
import shutil
import tempfile

_data_dir = tempfile.mkdtemp(prefix="email-sifting-tests-")
atexit.register(shutil.rmtree, _data_dir, ignore_errors=True)
os.environ["EMAIL_SIFTING_DATA_DIR"] = _data_dir
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"
