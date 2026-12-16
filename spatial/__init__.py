"""
spatial — the Room Spec side of the World Agent (pure Python, no `unreal`, standard library only).

    registry   furniture types: parts (what UE builds), footprints (what blocks walking), surfaces (where things go)
    geometry   small 2D helpers (exact for yaw = multiples of 90)
    schema     load / save / structural checks for a Room Spec (JSON)
    scene      derived geometry of a whole spec: all parts, footprints, surfaces, spots
    legacy_v3  exports the hand-made v3 study (constants in ue_room.py) as a spec

Must stay importable by Unreal's embedded Python, so: no numpy, no 3.12+ syntax.
Units cm; x = depth from the front (open) wall, y = left -> right, z = height above the room floor.
"""
