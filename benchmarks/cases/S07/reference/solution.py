def flatten(obj: dict) -> dict:
        out: dict = {}

        def walk(val, prefix: str) -> None:
            if isinstance(val, dict):
                if not val:
                    if prefix:
                        out[prefix] = {}
                else:
                    for k, v in val.items():
                        key = f"{prefix}.{k}" if prefix else str(k)
                        walk(v, key)
            elif isinstance(val, list):
                if not val:
                    if prefix:
                        out[prefix] = []
                else:
                    for i, v in enumerate(val):
                        key = f"{prefix}.{i}" if prefix else str(i)
                        walk(v, key)
            else:
                if prefix:
                    out[prefix] = val

        walk(obj, "")
        return out


def unflatten(flat: dict) -> dict:
    root: dict = {}

    def set_path(node, segs: list[str], val):
        seg = segs[0]
        last = len(segs) == 1
        if isinstance(node, list):
            idx = int(seg)
            while len(node) <= idx:
                node.append(None)
            if last:
                node[idx] = val
                return
            want_list = segs[1].isdigit()
            if not isinstance(node[idx], (list, dict)):
                node[idx] = [] if want_list else {}
            set_path(node[idx], segs[1:], val)
        else:
            if last:
                node[seg] = val
                return
            want_list = segs[1].isdigit()
            child = node.get(seg)
            if not isinstance(child, (list, dict)) or (want_list and not isinstance(child, list)) or (not want_list and not isinstance(child, dict)):
                node[seg] = [] if want_list else {}
            set_path(node[seg], segs[1:], val)

    for path, value in flat.items():
        segs = str(path).split(".")
        set_path(root, segs, value)
    return root
