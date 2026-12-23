import os
import subprocess
import sys


def open_directory(directory):
    if os.name == 'nt':
        os.startfile(str(directory))
    else:
        command = 'open' if sys.platform == 'darwin' else 'xdg-open'
        subprocess.Popen([command, str(directory)], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
