import copy
import os

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CONFIG = os.path.join(ROOT, "config", "settings.yaml")


def path(p):
    """relativna cesta z configu -> absolutna"""
    return p if os.path.isabs(p) else os.path.join(ROOT, p)


def load_config(file=None):
    with open(file or DEFAULT_CONFIG, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    return cfg


def controller_params(cfg, name):
    """spolocne parametre + specificke pre dany riadiaci algoritmus"""
    p = copy.deepcopy(cfg["controllers"]["common"])
    p.update(cfg["controllers"].get(name, {}) or {})
    return p
