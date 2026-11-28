"""Keep saved result text language-neutral; translate before formatting."""
import json
import re
from . import translations

PREFIX = '@SF:'


def message(template, *args):
    return PREFIX + json.dumps({'text': template, 'args': args}, ensure_ascii=False)


def join(separator, values):
    return PREFIX + json.dumps({'join': list(values), 'separator': separator}, ensure_ascii=False)


def render(value):
    if not isinstance(value, str):
        return value
    if value.startswith(PREFIX):
        try:
            data = json.loads(value[len(PREFIX):])
            if 'join' in data:
                return data['separator'].join(render(v) for v in data['join'])
            return translations.pgettext_iface(data['text']).format(*(
                render(v) if isinstance(v, str) and v.startswith(PREFIX) else v
                for v in data['args']))
        except (ValueError, KeyError, TypeError, IndexError):
            return value
    # Results saved by earlier releases contain the formatted English text.
    match = re.fullmatch(r'(\d+) / (\d+) tris in (\d+) spots', value)
    if match:
        return translations.pgettext_iface('{0} / {1} tris in {2} spots').format(*match.groups())
    match = re.fullmatch(r'(\d+) tris, (\d+)%', value)
    if match:
        return translations.pgettext_iface('{0} tris, {1:.0f}%').format(int(match[1]), float(match[2]))
    if re.fullmatch(r'(volume|size) -\d+%(, (volume|size) -\d+%)*', value):
        return ', '.join(translations.pgettext_iface(kind + ' -{0:.0f}%').format(float(amount))
                         for kind, amount in re.findall(r'(volume|size) -(\d+)%', value))
    if value.endswith(' of the LOD'):
        return translations.pgettext_iface('{0} of the LOD').format(value[:-11])
    return translations.pgettext_iface(value)
