"""Report HOME intent filters from an Android aapt xmltree dump (offline only)."""
import argparse
import json
import re
from pathlib import Path


def audit(text):
    stack = []
    result = []
    package = None
    for line in text.splitlines():
        element = re.match(r'^(\s*)E: ([\w.-]+)', line)
        if element:
            indent, name = len(element.group(1)), element.group(2)
            while stack and stack[-1]['indent'] >= indent:
                stack.pop()
            node = {'indent': indent, 'kind': name, 'attrs': {}, 'children': []}
            if stack:
                stack[-1]['children'].append(node)
            stack.append(node)
            continue
        attr = re.match(r'^\s*A: (?:android:)?([\w.-]+)(?:\(0x[0-9a-fA-F]+\))?="([^"]*)"', line)
        if attr and stack:
            stack[-1]['attrs'][attr.group(1)] = attr.group(2)
            if stack[-1]['kind'] == 'manifest' and attr.group(1) == 'package':
                package = attr.group(2)
        # A filter can only be evaluated after its full child list is read.
    def walk(node):
        if node['kind'] in ('activity', 'activity-alias'):
            for f in node['children']:
                if f['kind'] != 'intent-filter':
                    continue
                names = {(child['kind'], child['attrs'].get('name')) for child in f['children']}
                if ('category', 'android.intent.category.HOME') in names:
                    result.append({'component': node['attrs'].get('name'),
                                   'kind': node['kind'],
                                   'main': ('action', 'android.intent.action.MAIN') in names,
                                   'default': ('category', 'android.intent.category.DEFAULT') in names})
        for child in node['children']:
            walk(child)
    # The manifest is the first element left on the stack.
    if stack:
        walk(stack[0])
    return {'package': package, 'home_filters': result,
            'scope': 'offline manifest only; enabled state, resolution and launch not verified'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('xmltree', type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.xmltree.read_text(errors='replace')), indent=2))


if __name__ == '__main__':
    main()
