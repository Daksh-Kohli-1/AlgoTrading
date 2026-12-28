"""Start with: python run.py   (capture works even if no browser is open)"""
import os, sys

os.chdir(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.getcwd())
import auto
from streamlit.web import cli

auto.start()
sys.argv = ["streamlit", "run", "app.py"]
sys.exit(cli.main())
