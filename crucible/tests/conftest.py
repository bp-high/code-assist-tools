import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(os.path.dirname(ROOT), "jev"))   # shared Jev seam

FIXTURE = os.path.join(ROOT, "fixtures", "sample.gitlog.txt")
