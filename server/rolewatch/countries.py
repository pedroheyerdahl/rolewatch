"""Country names and regions shared by search, screening, and board readers."""
import json
from pathlib import Path

COUNTRIES = json.loads(Path(__file__).with_name("countries.json").read_text())
