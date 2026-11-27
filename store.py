"""Estado dos pedidos guardado em JSON, para sobreviver a reinícios do container."""
import json
import os
from pathlib import Path

STATE_FILE = Path(os.getenv("STATE_FILE", Path(__file__).parent / "data" / "requests.json"))


def load() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        # não apagar um ficheiro estragado: guarda-o ao lado e começa vazio
        broken = STATE_FILE.with_suffix(".broken.json")
        print(f"State file unreadable ({e}); moved to {broken}")
        STATE_FILE.replace(broken)
        return {}


def save(data: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    tmp.replace(STATE_FILE)  # atómico: nunca fica meio escrito
