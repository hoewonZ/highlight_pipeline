"""Consistent plain-text console sections, including Chinese label alignment."""
import unicodedata
from pipeline.progress import progress


def section(tag, title):
    print(f'\n[{tag}] ---- {title} ' + '-' * 24, flush=True)


def summary(tag, title, items):
    items = list(items)
    width = max((sum(2 if unicodedata.east_asian_width(c) in 'WF' else 1 for c in label)
                 for label, _ in items), default=0)
    section(tag, title)
    for label, value in items:
        label_width = sum(2 if unicodedata.east_asian_width(c) in 'WF' else 1 for c in label)
        print(f'[{tag}]   {label}' + ' ' * (width - label_width) + f' : {value}', flush=True)
    print(f'[{tag}] ' + '-' * 54, flush=True)
