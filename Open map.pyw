"""Open this folder's verified map with its authenticated background checker."""
from pathlib import Path
import sys
import webbrowser

sys.dont_write_bytecode = True
root = Path(__file__).absolute().parent
sys.path.insert(0, str(root / "mapfresh"))
from helper import serve

try:
    serve(open_map=True)
except OSError as error:
    if getattr(error, "winerror", None) != 10048:
        raise
    # An existing helper can serve repeated opens. The page verifies its edition.
    webbrowser.open((root / "index.html").as_uri())
