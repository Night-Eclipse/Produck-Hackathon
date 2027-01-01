"""Interactive opt-in for the local API. No secrets in files, flags or shell history."""
import getpass
import os
import sys
import warnings
import server

if __name__ == '__main__':
    if not sys.stdin.isatty():
        sys.exit('Use an interactive terminal for protected input.')
    warnings.filterwarnings('error', category=getpass.GetPassWarning)
    try:
        key = getpass.getpass('Produck key (live calls may use credits): ').strip()
    except (getpass.GetPassWarning, EOFError, KeyboardInterrupt):
        sys.exit('Protected input unavailable or cancelled.')
    if not key or not key.isascii() or not key.isprintable() or ' ' in key:
        sys.exit('Invalid input format.')
    os.environ['PRODUCK_API_KEY'] = key
    del key
    try:
        server.main()
    finally:
        os.environ.pop('PRODUCK_API_KEY', None)
