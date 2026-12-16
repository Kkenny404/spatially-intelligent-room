"""
legacy_v3.py — exports the hand-made v3 study as a Room Spec.

Reads the layout constants from ue_room.py the same way walkmap.py does (the slice from "BASE = 10.0"
to "# label, shape, scale", plus the OBJECTS list after it), so ue_room.py stays the source for v3
and nothing in it has to change.

    python3 -m spatial.legacy_v3            # writes specs/room_v3.json
"""
import ast
import os

from . import registry
from . import scene
from . import schema

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UE_ROOM = os.path.join(HERE, "ue_room.py")
OUT = os.path.join(HERE, "specs", "room_v3.json")


def constants(path=UE_ROOM):
    src = open(path, encoding="utf-8").read()
    ns = {}
    exec(src[src.index("BASE = 10.0"):src.index("# label, shape, scale")], ns)
    tail = src[src.index("OBJECTS = ["):]
    ns["OBJECTS"] = ast.literal_eval(tail[len("OBJECTS = "):tail.index("]\n") + 1])
    return ns


def _centre(xr, yr):
    return [(xr[0] + xr[1]) / 2, (yr[0] + yr[1]) / 2]


def _local(centre, pts):
    return [[p[0] - centre[0], p[1] - centre[1]] for p in pts]


def _obj(oid, type_name, pos, size, z=0, yaw=0, params=None, **extra):
    o = registry.get(type_name).new(oid, pos, yaw=yaw, z=z, size=size)
    o["params"] = params or {}
    o.update(extra)
    return o


def export(ns=None):
    ns = ns or constants()
    objs = []

    sx, sy = ns["SHELF_X"], ns["SHELF_YR"]
    c = _centre(sx, sy)
    objs.append(_obj("shelf", "tall_shelf", c, [sx[1] - sx[0], sy[1] - sy[0], ns["SHELF_BOARDS"][-1] + 40],
                     params={"boards": list(ns["SHELF_BOARDS"]), "spot_y": [y - c[1] for y in ns["SHELF_Y"]],
                             "thick": 3, "spot_name": "shelf"}))

    ws = ns["WALL_SHELF"]
    c = _centre(ws["x"], ws["y"])
    objs.append(_obj("wall_shelf", "wall_shelf", c, [ws["x"][1] - ws["x"][0], ws["y"][1] - ws["y"][0], 3],
                     z=ws["top"] - 3, params={"spot_y": [y - c[1] for y in ns["WALL_SHELF_Y"]], "spot_name": "wall"}))

    def table(oid, type_name, d, spots, name, style):
        c = _centre(d["x"], d["y"])
        return _obj(oid, type_name, c, [d["x"][1] - d["x"][0], d["y"][1] - d["y"][0], d["top"]],
                    params={"thick": 4, "leg": 5, "spots": _local(c, spots), "spot_name": name},
                    style={"main": style})

    objs.append(table("desk", "desk", ns["DESK"], ns["DESK_SPOTS"], "desk", "wood"))

    ch = ns["CHAIR"]
    objs.append(_obj("chair", "chair", list(ch["centre"]), [ch["size"], ch["size"], ch["back"]], yaw=ch["yaw"],
                     params={"seat": ch["seat"]}))

    rug = ns["RUG"]
    objs.append(_obj("rug", "rug", _centre(rug["x"], rug["y"]),
                     [rug["x"][1] - rug["x"][0], rug["y"][1] - rug["y"][0], rug["thick"]]))

    s = ns["SOFA"]
    c = _centre(s["x"], s["y"])
    objs.append(_obj("sofa", "sofa", c, [s["x"][1] - s["x"][0], s["y"][1] - s["y"][0], s["back"]],
                     params={"seat": s["seat"], "back_depth": s["back_depth"],
                             "spots": _local(c, ns["SOFA_SPOTS"]), "spot_name": "sofa"}))

    objs.append(table("coffee", "coffee_table", ns["COFFEE"], ns["COFFEE_SPOTS"], "coffee", "light_wood"))
    objs.append(table("side_table", "side_table", ns["SIDE_TABLE"], ns["SIDE_SPOTS"], "side", "wood"))

    lamp = ns["FLOOR_LAMP"]
    objs.append(_obj("lamp", "floor_lamp", list(lamp["centre"]), [36, 36, lamp["height"]]))

    spec = {
        "meta": {"schema": schema.SCHEMA_VERSION, "name": "room_v3", "version": 0,
                 "source": "legacy_v3: exported from the constants in ue_room.py (layout v3)", "history": []},
        "room": {"x": ns["ROOM_X"], "y": ns["ROOM_Y"], "wall_h": ns["WALL_H"],
                 "doorway": {"y": list(ns["DOORWAY"]["y"]), "height": ns["DOORWAY"]["height"]},
                 "floor_spots": [list(p) for p in ns["FLOOR_SPOTS"]],
                 "eye_home": list(ns["EYE_HOME"]), "look_home": list(ns["LOOK_HOME"])},
        "objects": objs,
    }

    # small objects, each on its start spot (bottom-centre on the spot, as place_on() does)
    spots = scene.spots(spec)
    for label, shape, scale, rgb, start in ns["OBJECTS"]:
        x, y, z = spots[start]
        o = _obj(label, "item", [x, y], [round(v * 100, 6) for v in scale], z=z,
                 params={"shape": shape}, style={"main": list(rgb)}, on=start)
        spec["objects"].append(o)
    return spec


def main():
    spec = export()
    errors = schema.check(spec)
    if errors:
        raise SystemExit(f"exported spec has structural errors: {errors}")
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    schema.save(spec, OUT)
    print(f"wrote {OUT}: {len(spec['objects'])} objects, {len(scene.spots(spec))} spots, "
          f"{len(scene.parts(spec))} parts")


if __name__ == "__main__":
    main()
