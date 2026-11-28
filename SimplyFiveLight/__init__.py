from . import ui_text

import textwrap


DEFAULT_LOD_SUFFIX = "_lod_"


_lod_re_cache = {}


def get_lod_suffix():
    """The user-configured text between the base object name and the LOD
    index (AddonPreferences). Falls back to the default during early
    registration or if the user empties the field."""
    try:
        suffix = bpy.context.preferences.addons[__name__].preferences.lod_suffix
    except Exception:
        return DEFAULT_LOD_SUFFIX
    return suffix if suffix else DEFAULT_LOD_SUFFIX


def suspend_edit_mode(context):
    """Drop to Object Mode for the duration of a generation and report which
    object was being edited. Mandatory, not cosmetic: regeneration removes the
    old object, and removing one that is still in Edit Mode leaks its edit
    mesh. Returns the object's name, or None."""
    obj = context.object
    if obj is None or obj.mode != 'EDIT':
        return None
    name = obj.name
    bpy.ops.object.mode_set(mode='OBJECT')
    return name


def stopped_midway(op, context):
    """An unexpected error inside a generation: the scene is part way through,
    lod_0 renamed or copied and some levels built. FINISHED, not CANCELLED, so
    the partial work gets an undo step of its own and one Ctrl+Z takes all of
    it back; a failed operator pushes none. Edit Mode comes back first."""
    traceback.print_exc()
    try:
        resume_edit_mode(context, getattr(op, '_editing', None))
    except Exception:
        traceback.print_exc()
    op.report({'ERROR'}, ui_text.render(bpy.app.translations.pgettext_rpt('Generation stopped part way - see System Console. Ctrl+Z undoes what it did.')))
    return {'FINISHED'}


def follow_rename(editing, lod0):
    """resolve_lod0 renames an unsuffixed source to <base>_lod_0, and
    resume_edit_mode looks the object up by name - so without this the user
    is never put back into Edit Mode on the first generation of an object,
    whether it succeeds or fails. Every path that resolves lod0 while the
    user was editing passes its name through here."""
    if editing and editing not in bpy.data.objects and lod0 is not None:
        return lod0.name
    return editing


def resume_edit_mode(context, name):
    """Re-enter Edit Mode on that object once it has been rebuilt, if the
    preference asks for it. The object is looked up by name because
    regeneration replaced it with a new datablock."""
    if not name:
        return
    try:
        if not bpy.context.preferences.addons[__name__].preferences.restore_edit_mode:
            return
    except Exception:
        return
    obj = bpy.data.objects.get(name)
    if obj is None or obj.type != 'MESH' or obj.name not in context.view_layer.objects:
        return
    if obj.hide_get() or not obj.visible_get():
        return
    for other in context.view_layer.objects:
        other.select_set(other is obj)
    context.view_layer.objects.active = obj
    try:
        bpy.ops.object.mode_set(mode='EDIT')
    except RuntimeError as exc:
        print(f"[LOD Generator] Could not return to Edit Mode on {name}: {exc}")


def lod_name(base, index):
    return f"{base}{get_lod_suffix()}{index}"


def match_lod_name(name):
    """re.Match with group(1) = base, group(2) = index, or None. Compiled
    per suffix and cached, so a suffix change in Preferences applies
    immediately."""
    suffix = get_lod_suffix()
    regex = _lod_re_cache.get(suffix)
    if regex is None:
        regex = re.compile(rf'^(.*){re.escape(suffix)}(\d+)$')
        _lod_re_cache[suffix] = regex
    return regex.match(name)


SIM_MODIFIERS = frozenset((
    'CLOTH', 'SOFT_BODY', 'FLUID', 'DYNAMIC_PAINT', 'PARTICLE_SYSTEM',
    'EXPLODE',
))


def snapshot_simulation(dup, src):
    """Give the copy the shape the source actually has on this frame, as plain
    mesh data, and drop the modifiers that produced it. Everything is baked,
    not just the simulation: a modifier left behind would apply a second time
    on top of a mesh that already includes it."""
    dg = bpy.context.evaluated_depsgraph_get()
    me = bpy.data.meshes.new_from_object(
        src.evaluated_get(dg), preserve_all_data_layers=True, depsgraph=dg)
    old, name = dup.data, dup.data.name
    dup.data = me
    if old.users == 0:
        bpy.data.meshes.remove(old)
    me.name = name
    dup.modifiers.clear()
    print(f"[LOD Generator] {src.name} is driven by a simulation cache - "
          f"{dup.name} is a snapshot of frame "
          f"{bpy.context.scene.frame_current}, with its modifiers applied. A "
          f"plain copy would carry an empty cache and come out the wrong shape")


def drop_physics_roles(dup):
    """The copy is a LOD base, not a second participant in the simulation.
    Without this the scene ends up with two colliders in the same place and two
    rigid bodies - measured - which changes what every other sim does. The
    original keeps its roles; it is the user's object and stays untouched, and
    the rename path leaves exactly one of each, so this is what makes the
    switch not change the scene."""
    for mod in [m for m in dup.modifiers if m.type == 'COLLISION']:
        dup.modifiers.remove(mod)
    if getattr(dup, "field", None) is not None and dup.field.type != 'NONE':
        dup.field.type = 'NONE'
    world = getattr(bpy.context.scene, "rigidbody_world", None)
    for coll in (getattr(world, "collection", None),
                 getattr(world, "constraints", None)) if world else ():
        if coll is not None and dup.name in coll.objects:
            coll.objects.unlink(dup)


LODGEN_COPY_OF = "lodgen_copy_of"


_RENAME_NOTES = []


def _begin_run(levels=None):
    """Every generation starts here. Rename notes are per run. A warning
    closed with its X shows again once what it reports is made anew: all of
    them after a whole run (levels None), only those levels' result boxes
    after Generate This LOD - the source's notices were not re-read."""
    _RENAME_NOTES.clear()
    if levels is None:
        _SOURCE_CHECK_RESULTS.clear()
        _dismissed_notes.clear()
        return
    tags = tuple(f"result{i}|" for i in levels)
    _dismissed_notes.difference_update(
        [k for k in _dismissed_notes if k.startswith(tags)])


def _note_rename(old, new):
    line = f"{old} -> {new}"
    if line not in _RENAME_NOTES:
        _RENAME_NOTES.append(line)
    print(f"[LOD Generator] name taken, renamed: {line}")


def _publish_rename_note(props, owners):
    props.rename_note = "\n".join(_RENAME_NOTES)
    props.rename_note_for = "\n".join(o for o in owners if o)


def _rename_owns(props, base):
    """Is the stored rename note about the family now on screen?"""
    if not props.rename_note:
        return False
    owners = [x for x in props.rename_note_for.splitlines() if x]
    return not owners or base in owners


def duplicate_as_lod0(obj, base):
    """Don't Touch Original: lod_0 becomes a copy and the source is parked
    hidden, keeping its name, its mesh and its vertex order. Hidden for renders
    too, or the scene would silently carry the geometry twice."""
    dup = obj.copy()
    dup.data = obj.data.copy()
    dup.name = lod_name(base, 0)
    dup.data.name = dup.name
    # Tells our own zero level from a stranger holding the same name: without
    # it resolve_lod0 adopted whatever was called '<base><suffix>0' and handed
    # a foreign object to the simplifier.
    dup[LODGEN_COPY_OF] = obj.name
    for coll in (obj.users_collection or (bpy.context.scene.collection,)):
        # object.copy() already puts a rigid body into RigidBodyWorld, and
        # linking it a second time raises - which killed the whole generation.
        if dup.name not in coll.objects:
            coll.objects.link(dup)
    if any(m.type in SIM_MODIFIERS for m in obj.modifiers):
        snapshot_simulation(dup, obj)
    drop_physics_roles(dup)
    try:
        bpy.context.view_layer.update()
        obj.select_set(False)
        dup.select_set(True)
        bpy.context.view_layer.objects.active = dup
    except (RuntimeError, ReferenceError) as exc:
        print(f"[LOD Generator] Could not select the copy of {obj.name}: {exc}")
    try:
        obj.hide_set(True)
    except RuntimeError as exc:
        print(f"[LOD Generator] Could not hide {obj.name}: {exc}")
    obj.hide_render = True
    return dup


def _flush_rename():
    try:
        bpy.context.view_layer.update()
    except Exception:
        pass


def _is_our_lod0(lod0, src_name=None):
    """Is this lod_0 a Don't Touch Original copy - of src_name, when given?
    Copies written before the marker existed carry none, so they are
    recognised by the source parked beside them instead: the base name, hidden
    from renders, and the same vertex and polygon counts. A wrong answer there
    costs the old behaviour, which adopted any lod_0 by name alone."""
    marked = lod0.get(LODGEN_COPY_OF)
    if isinstance(marked, str):
        return src_name is None or marked == src_name
    m = match_lod_name(lod0.name)
    if m is None:
        return False
    parked = bpy.data.objects.get(m.group(1))
    if parked is None or (src_name is not None and parked.name != src_name):
        return False
    a, b = getattr(parked, "data", None), getattr(lod0, "data", None)
    return bool(parked.hide_render
                and getattr(a, "vertices", None) is not None
                and getattr(b, "vertices", None) is not None
                and len(a.vertices) == len(b.vertices)
                and len(a.polygons) == len(b.polygons))


def _free_name(candidates):
    """First candidate no object holds. bpy.data, not the view layer: a name
    taken in a hidden collection collides just as hard."""
    name = None
    for name in candidates:
        if name not in bpy.data.objects:
            return name
    return name


def _fit_base(name):
    """Blender cuts an object name at 63 bytes (255 from 5.0) - from the end,
    so the level number would go and the family could not be found again. The
    base leaves room for the suffix, a 3-digit level and a '_NNN' clash tail."""
    limit = 255 if bpy.app.version >= (5, 0, 0) else 63
    room = limit - len(get_lod_suffix().encode()) - 3 - 4
    raw = name.encode()
    if len(raw) <= room:
        return name
    return raw[:room].decode(errors="ignore")


def _parking_name():
    """A short free name for a level parked during its rebuild: '<name>.x'
    would be cut back to the level's own name at Blender's length limit."""
    return _free_name([f"sf_parked_{n}" for n in range(10000)])


def _can_replace_level(existing, source):
    if existing is None:
        return True
    owned = (is_lod_placeholder(existing) or
             (existing.type == 'MESH' and ('lodgen_error' in existing or existing.get(LODGEN_REMESH_OF))))
    return owned and existing.is_editable and set(existing.users_scene).issubset(source.users_scene)


def _resolve_family_base(obj, name=None):
    """(base, its lod_0 or None) for a source carrying no LOD suffix. Walks
    '<name>', '<name>_1', '<name>_2', ... until the lod_0 slot is free or holds
    one of our own copies of this same object. A taken slot used to send the
    rename to the '.001' Blender picks, which match_lod_name does not
    recognise, or hand the stranger holding it to the simplifier. name
    overrides obj.name as the base, for a source already parked under
    another name."""
    name = _fit_base(name or obj.name)
    base = existing = None
    for n in range(1000):
        base = name if n == 0 else f"{name}_{n}"
        existing = bpy.data.objects.get(lod_name(base, 0))
        if existing is not None and existing != obj and not (
                existing.type == 'MESH' and existing.name in bpy.context.view_layer.objects
                and _is_our_lod0(existing, obj.name)):
            continue
        levels = (bpy.data.objects.get(lod_name(base, i)) for i in range(1, MAX_LODS + 1))
        if existing is None:
            # Without a source object, an orphaned mesh is another asset.
            if all(level is None or (is_lod_placeholder(level) and _can_replace_level(level, obj))
                   for level in levels):
                return base, None
        elif all(_can_replace_level(level, existing) for level in levels):
            return base, existing
    raise RuntimeError(f"No free LOD family for {name}")


def resolve_lod0(obj):
    """Return (base_name, lod0_object). Renames obj to '<name><suffix>0' the
    first time any LOD is generated for it, per the naming convention the
    whole LOD family (index 0 = original, 1..N = generated) relies on.

    Both name clashes around an existing lod_0 are resolved here rather than
    refused, and every rename is recorded for the panel."""
    m = match_lod_name(obj.name)
    if m:
        base = m.group(1)
        if m.group(2) == '0':
            available, copy = _resolve_family_base(obj, base)
            if available != base:
                # Imported families can already have artist-authored levels.
                # Generate into a separate family and keep their IDs intact.
                _note_rename(obj.name, lod_name(available, 0))
                if copy is None:
                    copy = duplicate_as_lod0(obj, available)
                    _flush_rename()
                return available, copy
            if not keep_original_enabled() or _is_our_lod0(obj):
                return base, obj
            # The user's own object already holds the family name, so no copy
            # was made: Don't Touch Original protected nothing while Optimize
            # for GPU rewrote that object's vertex order. Park the original
            # under _original and let the copy take the name.
            old_name = obj.name
            obj.name = _free_name(
                [f"{old_name}_original"]
                + [f"{old_name}_original_{n}" for n in range(1, 1000)])
            if obj.data:
                obj.data.name = obj.name
            _note_rename(old_name, obj.name)
            lod0 = duplicate_as_lod0(obj, base)
            _flush_rename()
            return base, lod0
        lod0 = bpy.data.objects.get(lod_name(base, 0))
        if lod0 is not None and lod0.type == 'MESH' and lod0.name in bpy.context.view_layer.objects:
            return resolve_lod0(lod0)
        # The family lost its lod_0: the selected level starts a family of
        # its own, X_lod_2 -> X_lod_2_lod_0. Taken as X's lod_0 it was the
        # object generate_one_lod removed when rebuilding level 2.
        name = obj.name
        if keep_original_enabled():
            # Parked out of family X too: regenerating X would otherwise
            # remove it by its level name.
            parked = _free_name([f"{name}_original"]
                                + [f"{name}_original_{n}" for n in range(1, 1000)])
            _note_rename(name, parked)
            obj.name = parked
            if obj.data:
                obj.data.name = parked
        base, lod0 = _adopt_source(obj, name)
        if lod0 is obj:
            _note_rename(name, obj.name)
        return base, lod0
    return _adopt_source(obj, obj.name)


def _adopt_source(obj, name):
    """resolve_lod0 for an object that is no family's level: renamed to
    <name>_lod_0, or copied there under Don't Touch Original."""
    base, existing = _resolve_family_base(obj, name)
    if base != name:
        _note_rename(lod_name(name, 0), lod_name(base, 0))
    if keep_original_enabled() or existing is not None:
        # An existing lod_0 means the copy was already made: never a second
        # one. It is the family's zero level with the switch off as well - the
        # name is taken, so renaming onto it is not an option.
        lod0 = existing if existing is not None else duplicate_as_lod0(obj, base)
    else:
        obj.name = lod_name(base, 0)
        if obj.data:
            obj.data.name = obj.name
        lod0 = obj
    _flush_rename()
    return base, lod0


def mesh_tri_count(me):
    return max(len(me.loops) - 2 * len(me.polygons), 0)


LODGEN_PLACEHOLDER = "lodgen_placeholder"


def is_lod_placeholder(obj):
    return obj is not None and LODGEN_PLACEHOLDER in obj


def families_by_base():
    """{base: {index: object}} for the whole file in one pass. find_lod_family
    walks every object per call, which is fine for one family and quadratic for
    a queue - a few hundred queued parts would rescan the scene once per part
    on every increment of the queue's preview slider."""
    out = {}
    for o in bpy.data.objects:
        m = match_lod_name(o.name)
        if m and o.type == 'MESH' and not is_lod_placeholder(o):
            out.setdefault(m.group(1), {})[int(m.group(2))] = o
    return out


def find_lod_family(base):
    """{lod_index: object} for every existing '<base><suffix>N' object."""
    family = {}
    if not base:
        return family
    for o in bpy.data.objects:
        m = match_lod_name(o.name)
        if m and o.type == 'MESH' and m.group(1) == base and not is_lod_placeholder(o):
            family[int(m.group(2))] = o
    return family


def _set_world_parent(obj, parent):
    """Re-parent without moving the object. Measured: a plain obj.parent = p
    shifts it whenever the parent is scaled or rotated, while storing the world
    matrix across the assignment holds to 1e-6."""
    if obj.parent is parent:
        return False
    mw = obj.matrix_world.copy()
    obj.parent = parent
    if parent is not None:
        obj.parent_type = 'OBJECT'
        obj.matrix_parent_inverse = parent.matrix_world.inverted_safe()
    obj.matrix_world = mw
    return True


def detach_children(obj, replacement=None):
    """Free the children before the parent is deleted. Removing a parent does
    NOT leave its children where they were - measured on a parent scaled 2x and
    rotated, the child kept its translation but came out with a different
    rotation and scale, because matrix_parent_inverse stops being applied."""
    for child in list(obj.children):
        _set_world_parent(child, replacement)


def _family_parent_base(source):
    """Base of the family a source hangs off, or None when its parent is not
    part of one - a plain group Empty with no LOD suffix is left alone."""
    if source is None or source.parent is None:
        return None
    m = match_lod_name(source.parent.name)
    if m:
        return m.group(1)
    # Don't Touch Original: the copy hangs off the parked original, whose
    # own family is named after its lod_0 copy.
    for o in bpy.data.objects:
        if o.get(LODGEN_COPY_OF) == source.parent.name:
            m = match_lod_name(o.name)
            if m:
                return m.group(1)
    return None


def _level_object(base, index, families, cache, missing, context, seen=frozenset()):
    """What stands for `base` at `index`: its real LOD, else a placeholder Empty
    created on demand and parented by this same rule. The recursion follows
    lod_0's parent chain, which Blender keeps a tree, and `seen` guards the
    rest."""
    key = (base, index)
    if key in cache:
        return cache[key]
    real = families.get(base, {}).get(index)
    if real is not None:
        cache[key] = real
        return real
    source = families.get(base, {}).get(0)
    if source is None or base in seen:
        cache[key] = None
        return None
    stand = bpy.data.objects.get(lod_name(base, index))
    if not is_lod_placeholder(stand):
        stand = None
    if stand is None:
        stand = bpy.data.objects.new(lod_name(base, index), None)
        msfs_data.copy_settings(source, stand)
        stand[LODGEN_PLACEHOLDER] = index
        stand.empty_display_type = 'PLAIN_AXES'
        stand.empty_display_size = 0.01
        for coll in (list(source.users_collection) or [context.collection]):
            coll.objects.link(stand)
    # Reported whether it was just created or reused: the parent's own mesh is
    # absent from this level either way, and that is what the note is about.
    missing.add(base)
    cache[key] = stand                  # before recursing, so a cycle stops
    stand.matrix_world = source.matrix_world.copy()
    pbase = _family_parent_base(source)
    _set_world_parent(stand, source.parent if pbase is None else _level_object(
        pbase, index, families, cache, missing, context, seen | {base}))
    return stand


def mirror_lod_hierarchy(context):
    """Every level under the same level of its parent. Returns (bases standing
    in, objects moved)."""
    families = families_by_base()
    cache, missing, moved = {}, set(), 0
    for base, family in sorted(families.items()):
        pbase = _family_parent_base(family.get(0))
        if pbase is None or pbase == base:
            continue
        for index in sorted(family):
            if index == 0:
                continue
            target = _level_object(pbase, index, families, cache, missing,
                                   context)
            if target is not None:
                moved += int(_set_world_parent(family[index], target))
    # A stand-in nobody hangs off is litter - the level it stood for was
    # generated since, or its children were deleted.
    for o in [o for o in bpy.data.objects if is_lod_placeholder(o)]:
        if not o.children:
            bpy.data.objects.remove(o, do_unlink=True)
    # Synced here as well: callers select the new LODs right after, and an
    # object just linked elsewhere is absent from the view layer until then.
    if sort_into_level_collections(context) or moved or missing:
        context.view_layer.update()
    return missing, moved


LODGEN_LEVEL_OF = "lodgen_level_of"


def _scene_collections(scene):
    """{collection: parent} over the scene's tree, the master mapped to None."""
    tree, stack = {scene.collection: None}, [scene.collection]
    while stack:
        c = stack.pop()
        for ch in c.children:
            if ch not in tree:
                tree[ch] = c
                stack.append(ch)
    return tree


def _level_group(obj, copies):
    """Model name for obj's level collections: its topmost ancestor without
    the suffix; a parked original goes by its lod_0 copy."""
    top = obj
    while top.parent is not None:
        top = top.parent
    for name in (top.name, copies.get(top.name)):
        m = match_lod_name(name) if name else None
        if m:
            return m.group(1), top
    return top.name, top


def _level_collection(tree, group, name, top):
    """The scene's collection `name`, made beside the group's other levels,
    else in the top object's collection. None when the name is held outside
    this scene: a new one would come out '<name>.001'."""
    coll = bpy.data.collections.get(name)
    if coll is not None and coll in tree:
        return coll
    if coll is not None and (coll.users or coll.library is not None):
        print(f"[LOD Generator] Collection {name} belongs to another scene - "
              f"its level stays where it is")
        return None
    parent = next((tree[c] for c in tree
                   if tree[c] is not None and c.get(LODGEN_LEVEL_OF) == group),
                  None)
    if parent is None:
        parent = next((c for c in top.users_collection if c in tree),
                      next(iter(tree)))
        while parent.get(LODGEN_LEVEL_OF) is not None and tree[parent] is not None:
            parent = tree[parent]
    if coll is None:
        coll = bpy.data.collections.new(name)
    coll[LODGEN_LEVEL_OF] = group
    parent.children.link(coll)
    tree[coll] = parent
    return coll


def sort_into_level_collections(context):
    """Collection per LOD Level: every LOD and stand-in of this scene into
    <model><suffix><N>. MSFS 2024 Collections mode takes each scene collection
    as one LOD (all_objects, nested ones included), grouped by its name less
    _LOD<n>. Idempotent; our collections left empty are removed. Returns the
    number of objects moved plus collections removed."""
    if not getattr(_addon_prefs(), "lod_collections", False):
        return 0
    scene = context.scene
    tree = _scene_collections(scene)
    copies = {o[LODGEN_COPY_OF]: o.name for o in bpy.data.objects
              if LODGEN_COPY_OF in o}
    moved = 0
    for o in sorted(scene.objects, key=lambda x: x.name):
        m = match_lod_name(o.name)
        if m is None or o.library is not None:
            continue
        group, top = _level_group(o, copies)
        home = _level_collection(tree, group, lod_name(group, int(m.group(2))), top)
        if home is None:
            continue
        # Only the scene's own tree: a rigid body world is a collection too.
        others = [c for c in o.users_collection
                  if c in tree and c is not home and c.library is None]
        if not others and home in o.users_collection:
            continue
        # Linked before unlinked: the object never leaves the view layer.
        if home not in o.users_collection:
            home.objects.link(o)
        for c in others:
            c.objects.unlink(o)
        moved += 1
    for c, parent in list(tree.items()):
        if (parent is not None and c.get(LODGEN_LEVEL_OF) is not None
                and c.library is None and not c.objects and not c.children):
            bpy.data.collections.remove(c)
            moved += 1
    return moved


def _hierarchy_note(missing):
    if not missing:
        return ""
    names = ", ".join(sorted(missing)[:3])
    if len(missing) > 3:
        names += ", ..."
    return names


REMOVE_FROM_ITEMS = [
    ('KEEP', "Keep", "Every level keeps this material"),
    ('1', "From LOD 1", "Gone from LOD 1 on"),
    ('2', "From LOD 2", "Gone from LOD 2 on"),
    ('3', "From LOD 3", "Gone from LOD 3 on"),
    ('4', "From LOD 4", "Gone from LOD 4 on"),
    ('5', "From LOD 5", "Gone from LOD 5 on"),
]


LINEUP_PROP = "lodgen_lineup_orig"


LINEUP_MOD_PROP = "lodgen_lineup_mod"


def _rig_bound(o):
    """A mesh the rig reads through its world matrix. Moved off its bones, a
    posed rig tears it apart: 130 units on the 200-unit skinnedman at lod_1."""
    if o.type != 'MESH':
        return False
    if o.parent is not None and o.parent_type == 'ARMATURE':
        return True
    return any(m.type == 'ARMATURE' and m.object is not None and m.show_viewport
               for m in o.modifiers)


def _add_lineup_offset(o, dx):
    """World-X shift after deformation: last in the stack, so the rig still
    sees the mesh at home. No texture, mid level 0 - strength is the offset."""
    try:
        mod = o.modifiers.new("SimplyFive Line Up", 'DISPLACE')
    except (RuntimeError, TypeError):
        return False
    if mod is None:
        return False
    mod.direction = 'X'
    mod.space = 'GLOBAL'
    mod.mid_level = 0.0
    mod.strength = dx
    o[LINEUP_MOD_PROP] = mod.name
    return True


def _depth(o):
    n = 0
    while o.parent is not None:
        o, n = o.parent, n + 1
    return n


def _set_world_in_order(context, jobs):
    """matrix_world on each (object, matrix), parents first. The setter reads
    the parent's current world, stale under an ancestor set in this pass until
    the view layer updates."""
    pending, last = False, None
    for o, mat in sorted(jobs, key=lambda j: _depth(j[0])):
        d = _depth(o)
        if pending and d != last:
            context.view_layer.update()
            pending = False
        o.matrix_world = mat
        pending, last = True, d


def subtree_objects(obj):
    """An object and everything parented under it, at any depth."""
    out, stack = [obj], [obj]
    while stack:
        for child in stack.pop().children:
            out.append(child)
            stack.append(child)
    return out


def _subtree_width_x(objects):
    """World-space X extent of a level and everything hanging off it. The LOD's
    own dimensions.x was enough while a LOD had no children; with the hierarchy
    mirrored each level carries a whole assembly and the rows overlapped."""
    lo = hi = None
    for o in objects:
        if o.type not in {'MESH', 'CURVE', 'SURFACE', 'FONT', 'META'}:
            continue
        for corner in o.bound_box:
            x = (o.matrix_world @ Vector(corner[:])).x
            lo = x if lo is None or x < lo else lo
            hi = x if hi is None or x > hi else hi
    return 0.0 if lo is None else hi - lo


def _lineup_restore(context):
    """Undo the 'Line Up LODs' arrangement: move every object that carries a
    stored original matrix back, and leave local view in any 3D viewport
    that's in it. Safe to call when the lineup isn't active."""
    props = context.scene.lodgen_light_props
    if not props.lineup_active:
        return
    jobs = []
    # This scene's objects only: another scene keeps its own line-up.
    for o in context.scene.objects:
        name = o.get(LINEUP_MOD_PROP)
        if name is not None:
            mod = o.modifiers.get(name)
            if mod is not None and mod.type == 'DISPLACE':
                o.modifiers.remove(mod)
            del o[LINEUP_MOD_PROP]
        stored = o.get(LINEUP_PROP)
        if stored is not None and len(stored) == 16:
            jobs.append((o, Matrix((stored[0:4], stored[4:8],
                                    stored[8:12], stored[12:16]))))
            del o[LINEUP_PROP]
    _set_world_in_order(context, jobs)
    for window in context.window_manager.windows:
        if window.scene is not context.scene:
            continue
        for area in window.screen.areas:
            if area.type != 'VIEW_3D':
                continue
            space = area.spaces.active
            if space.local_view is None:
                continue
            region = next((r for r in area.regions if r.type == 'WINDOW'), None)
            if region is None:
                continue
            try:
                with context.temp_override(window=window, area=area, region=region):
                    bpy.ops.view3d.localview(frame_selected=False)
            except Exception as exc:
                print(f"[LOD Generator] Could not leave local view: {exc}")
    props.lineup_active = False


def _preview_level(family, wanted, together=False):
    """The level a distance slider shows: wanted, else the nearest lower one
    the family has, else its first. A part excluded by Remove From stays hidden."""
    lower = max((i for i in family if i <= wanted), default=min(family))
    source = family.get(0)
    if source is not None and lower < wanted:
        omitted = source.get("lodgen_omitted_levels", 0)
        if any(omitted & (1 << i) for i in range(lower + 1, wanted + 1)):
            return None
        if together and "lodgen_omitted_levels" not in source:
            # Older files did not record intentional omissions.
            slots = [slot.material for slot in source.material_slots]
            if slots and len(mesh_ops.removed_slots(slots, wanted)) == len(slots):
                return None
    return lower


def _show_preview(context, families, wanted):
    together = len(families) > 1 and any(wanted in family for family in families)
    first = None
    for family in families:
        level = _preview_level(family, wanted, together)
        for idx, obj in family.items():
            obj.hide_set(idx != level)
            obj.select_set(idx == level)
        if first is None and level is not None:
            first = family[level]
    if first is not None:
        context.view_layer.objects.active = first


def _tag_base(obj, tag):
    """The base of the tree a tagged object (impostor, shadow proxy) was made
    from, else None."""
    src = str(obj.get(tag, "")).split("\n")[0]
    if not src:
        return None
    m = match_lod_name(src)
    return m.group(1) if m else src


def _impostor_base(obj):
    """The base of the tree an impostor was baked from, else None."""
    return _tag_base(obj, IMPOSTOR_SRC)


def _preview_families(context, obj):
    """Families the preview controls act on, the active object's first, each
    with its impostor as the last level. With Simplify Parts Together on,
    every part's: one asset, one level on screen. families_by_base walks the
    file once, however many parts there are."""
    m = match_lod_name(obj.name)
    bases = [_impostor_base(obj) or (m.group(1) if m else obj.name)]
    parts = together_parts(context, context.scene.lodgen_light_props)
    for part in parts or ():
        pm = match_lod_name(part.name)
        base = pm.group(1) if pm else part.name
        if base not in bases:
            bases.append(base)
    families = families_by_base() if len(bases) > 1 else {
        bases[0]: find_lod_family(bases[0])}
    out = []
    for base in bases:
        family = reachable_family(context, families.get(base, {}))
        if family:
            out.append(family)
    return out


def _on_lod_preview_change(self, context):
    """Distance-slider: 0 shows only lod_0, N shows only lod_N. Uses the
    exact same show/hide mechanism as the 'Only This LOD' buttons, so there
    is one single source of truth - no conflicting state between the two."""
    _lineup_restore(context)
    obj = context.active_object
    if obj is None:
        return
    families = _preview_families(context, obj)
    if not families:
        return
    # Past lod_count only to a level the Remesh tab built: his remesh at level
    # 2 with one LOD was out of reach, and Only This LOD, setting this slider,
    # was undone by the clamp. A stale level past lod_count stays out.
    top = max([self.lod_count] + [i for family in families for i, o in family.items()
                                  if o.get(LODGEN_REMESH_OF) or o.get(IMPOSTOR_SRC)])
    wanted = min(self.lod_preview, top)
    _show_preview(context, families, wanted)


LOD_SWITCH_TICK = 0.1


_LOD_SWITCH = {"key": None}


def _lod_switch_level(props, family, dist):
    """The furthest level whose distance (x Distance Scale) dist reaches; the
    family's first below every one."""
    level = min(family)
    for i in sorted(family):
        if 1 <= i <= MAX_LODS + 1 and dist >= (props.lod_switch_distances[i - 1]
                                            * props.lod_distance_scale):
            level = i
    return level


def _family_center(family):
    ref = family[min(family)]
    mid = sum((Vector(c) for c in ref.bound_box), Vector()) / 8.0
    return ref.matrix_world @ mid


def _lod_switch_apply(context, props):
    obj = context.view_layer.objects.active
    if obj is None or obj.mode != 'OBJECT' or obj.get("lodgen_cage"):
        return
    families = _preview_families(context, obj)
    eye = _viewer_eye(context)
    if not families or eye is None:
        return
    # A selected part may intentionally have no mesh at the next distance.
    available = {i for family in families for i in family}
    level = _lod_switch_level(props, available,
                              (_family_center(families[0]) - eye).length)
    key = (tuple(sorted(o.name for f in families for o in f.values())), level)
    if key == _LOD_SWITCH["key"]:
        return
    _LOD_SWITCH["key"] = key
    _show_preview(context, families, level)
    if props.lod_preview != level:
        props["lod_preview"] = level        # the slider shows it, no update call
    for win in context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def _lod_switch_tick():
    ctx = bpy.context
    scene = getattr(ctx, "scene", None)
    props = getattr(scene, "lodgen_light_props", None) if scene is not None else None
    if props is None or not props.lod_auto_switch:
        _LOD_SWITCH["key"] = None
        return None
    if props.lineup_active or mesh_job_busy():
        _LOD_SWITCH["key"] = None           # applied again once it is over
        return LOD_SWITCH_TICK
    try:
        _lod_switch_apply(ctx, props)
    except Exception:
        traceback.print_exc()
        props["lod_auto_switch"] = False    # once, not a trace every tick
        return None
    return LOD_SWITCH_TICK


def lod_switch_start():
    _LOD_SWITCH["key"] = None
    if not bpy.app.background and not bpy.app.timers.is_registered(_lod_switch_tick):
        bpy.app.timers.register(_lod_switch_tick, first_interval=0.0, persistent=True)


def _on_lod_auto_switch(self, context):
    if self.lod_auto_switch:
        _lineup_restore(context)
        lod_switch_start()


RESULT_FIELD_DEFAULTS = {
    "result_status": "", "result_for": "", "result_requested": 0,
    "result_tris": 0, "result_reason": "", "result_hint": "",
    "result_note": "", "result_level": "", "result_warnings": "",
}


GEN_NAV_EVENTS = {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE', 'MIDDLEMOUSE', 'WHEELUPMOUSE',
                  'WHEELDOWNMOUSE', 'WHEELINMOUSE', 'WHEELOUTMOUSE', 'TRACKPADPAN',
                  'TRACKPADZOOM', 'MOUSEROTATE', 'MOUSESMARTZOOM', 'NDOF_MOTION',
                  'WINDOW_DEACTIVATE'}


def _mark_failed(slot, base, under_pixel=False):
    """A level that did not build: the last run's numbers go, or the box keeps
    showing them next to a level that is not there, and says so instead.
    under_pixel: the distance target collapsed the whole object."""
    for f, default in RESULT_FIELD_DEFAULTS.items():
        setattr(slot, f, default)
    slot.result_for = base
    slot.result_status = 'FAILED'
    slot.result_level = 'ERROR'
    if under_pixel:
        slot.result_reason = "The whole object is under a pixel at this distance."
        slot.result_hint = "Lower the distance, or hide the object from here in the engine."
        return
    slot.result_reason = "This level was not built."
    slot.result_hint = "Details are in the System Console."


def in_view_layer(context, obj):
    """hide_set, select_set and making an object active all raise RuntimeError
    on an object outside the view layer, and find_lod_family walks
    bpy.data.objects - so a LOD parked in a collection whose outliner checkbox
    is unticked reaches every visibility path. hide_get does NOT raise, which
    is why the panel survives this and only the operators break."""
    if obj is None:
        return False
    try:
        return obj.name in context.view_layer.objects
    except Exception:
        return False


def reachable_family(context, family):
    """A family with the members Blender will not let us touch dropped."""
    return {i: o for i, o in family.items() if in_view_layer(context, o)}


def _cancel_deferred_calls():
    for fn in tuple(_DEFERRED_CALLS):
        if bpy.app.timers.is_registered(fn):
            bpy.app.timers.unregister(fn)
    _DEFERRED_CALLS.clear()


def _arm_uv_repair(scenes=None):
    """Initialize legacy saved slots from the fixed mode defaults."""
    global _applying_preset
    for scene in bpy.data.scenes if scenes is None else scenes:
        if getattr(scene, 'library', None) is not None:
            continue
        props = getattr(scene, 'lodgen_light_props', None)
        if props is None:
            continue
        for i in range(1, MAX_LODS + 1):
            slot = getattr(props, f'lod_{i}', None)
            if slot is None or slot.is_property_set('repair_uv_islands'):
                continue
            preset = get_mode_preset(slot.simplify_mode)
            _applying_preset = True
            try:
                slot.repair_uv_islands = bool(preset and preset['repair_uv_islands'])
            except Exception:
                pass
            finally:
                _applying_preset = False


def _viewer_eye(context):
    """Where the first 3D view looks from (the scene camera in camera view),
    world space, or None."""
    wm = getattr(context, "window_manager", None)
    for win in (wm.windows if wm is not None else []):
        for area in win.screen.areas:
            if area.type != 'VIEW_3D':
                continue
            rv3d = area.spaces.active.region_3d
            if rv3d is None:
                continue
            if rv3d.view_perspective == 'CAMERA' and context.scene.camera is not None:
                return context.scene.camera.matrix_world.translation.copy()
            return rv3d.view_matrix.inverted().translation.copy()
    return None


def _pref(name, default=True):
    """Preferences are absent during early registration; the fallback repeats
    the property default so behaviour never changes with the read failing."""
    try:
        return bool(getattr(bpy.context.preferences.addons[__name__].preferences,
                            name))
    except Exception:
        return default


def _addon_prefs():
    try:
        return bpy.context.preferences.addons[__name__].preferences
    except Exception:
        return None


def keep_original_enabled():
    return _pref("keep_original", False)


def check_duplicates_enabled():
    return _pref("check_duplicate_faces")


def drop_duplicates_enabled():
    """The removal is part of the scan's feature: without the scan there is no
    mask, and running it anyway would pay the same cost the scan was skipped
    to avoid."""
    return _pref("check_duplicate_faces") and _pref("remove_duplicate_faces")


def fill_new_holes_enabled():
    return _pref("fill_new_holes", True)


def check_silhouette_enabled():
    return _pref("check_silhouette", True)


def check_unwrapped_uv_enabled():
    return _pref("check_unwrapped_uv")


def skip_unwrapped_uv_enabled():
    return _pref("check_unwrapped_uv") and _pref("skip_unwrapped_uv")


def uv_by_order_enabled():
    return _pref("uv_by_order")


def merge_settings():
    """(Merge by Distance on, Merge Threshold) from Preferences."""
    prefs = _addon_prefs()
    if prefs is None:
        return True, 0.0001
    return bool(prefs.merge_by_distance), float(prefs.merge_distance)


LODGEN_ERROR_M = "lodgen_error_m"


def pixel_size(distance):
    """Metres one pixel spans at distance metres: distance * 2 tan(FOV / 2)
    / screen height, both from Preferences."""
    prefs = _addon_prefs()
    height = getattr(prefs, "screen_height", 1440) or 1440
    fov = getattr(prefs, "camera_fov", math.radians(60.0))
    return distance * 2.0 * math.tan(fov / 2.0) / height


def metres_per_unit(context, obj):
    """Metres in one local unit of obj: Unit Scale times the largest axis of
    the world scale, parents included. The largest, so a non-uniform scale
    errs strict."""
    scale = max(abs(s) for s in obj.matrix_world.to_scale())
    return context.scene.unit_settings.scale_length * max(scale, 1e-12)


def world_extent(objs):
    """Largest axis of the objects' joint world bounding box, Blender units.
    Eight corners each, so draw() may call it."""
    lo = hi = None
    for o in objs:
        m = o.matrix_world
        for corner in o.bound_box:
            p = m @ Vector(corner)
            lo = p.copy() if lo is None else Vector(map(min, lo, p))
            hi = p.copy() if hi is None else Vector(map(max, hi, p))
    return max(hi - lo) if lo is not None else 0.0


def local_extent(obj):
    """Largest axis of obj's own bounding box, in its local units."""
    box = [Vector(c) for c in obj.bound_box]
    return max(max(c[k] for c in box) - min(c[k] for c in box) for k in range(3))


def length_text(context, metres):
    system = context.scene.unit_settings.system
    return bpy.utils.units.to_string(
        'METRIC' if system == 'NONE' else system, 'LENGTH', metres, precision=2)


def draw_distance_hint(layout, context, slot, obj, index=0, camera=True):
    """Under a distance level: its pixel as a length, and the object's size,
    so a model off scale (a centimetre FBX at 100x) shows before Generate."""
    tol = length_text(context, pixel_size(slot.target_distance))
    tr = translations.pgettext_iface
    if obj is not None and obj.type == 'MESH':
        size = world_extent([obj]) * context.scene.unit_settings.scale_length
        text = tr("Tolerance {}, object {}").format(
            tol, length_text(context, size))
    else:
        text = tr("Tolerance {}").format(tol)
    row = layout.row(align=True)
    if camera:
        # The camera is the button: the view backs off to this level's distance.
        op = row.operator("lodgenlight.view_lod_distance", text="",
                          icon='CAMERA_DATA', emboss=False, text_ctxt=translations.CONTEXT)
        op.lod_index = index
    row.label(text=text, translate=False)


def _decimate_finish_on(slot):
    """The Decimate finish chases a triangle count and the distance target
    has none: the switch keeps its value and sits the level out."""
    return slot.use_decimate_finish and slot.target_mode != 'DISTANCE'


def _discard_lod(obj):
    mesh = obj.data
    bpy.data.objects.remove(obj, do_unlink=True)
    if mesh is not None and mesh.users == 0:
        bpy.data.meshes.remove(mesh)


LOD_ORDER_WARNING = "This LOD has more triangles than the previous LOD. Review the LOD chain."


def check_lod_order(props, bases):
    """Diagnose actual adjacent levels after generation, without changing targets.
    Together compares the whole asset. A missing/failed neighbour is not zero.
    This never runs in draw and uses the stored mesh topology, not evaluation.
    """
    families = [find_lod_family(base) for base in bases]

    def slot_for(index):
        return getattr(props, f'lod_{index}')
    for i in range(1, props.lod_count + 1):
        slot = slot_for(i)
        if not set(bases).issubset(slot.result_for.split('\n')):
            continue
        warnings = [w for w in slot.result_warnings.splitlines() if w != LOD_ORDER_WARNING]
        previous = slot_for(i - 1) if i > 1 else None
        valid = previous is not None and slot.result_status != 'FAILED' and (not (previous.result_status == 'FAILED' and set(bases).issubset(previous.result_for.split('\n')))) and all((f.get(i) is not None and f.get(i - 1) is not None for f in families))
        if valid:

            def triangles(index):
                return sum((len(f[index].data.loops) - 2 * len(f[index].data.polygons) for f in families))
            if triangles(i) > triangles(i - 1):
                warnings.append(LOD_ORDER_WARNING)
        had_order = LOD_ORDER_WARNING in slot.result_warnings.splitlines()
        slot.result_warnings = '\n'.join(warnings)
        if warnings and (not slot.result_level):
            slot.result_level = 'INFO'
        elif had_order and (not warnings) and (slot.result_level == 'INFO') and (slot.result_status == 'OK') and (not (slot.result_reason or slot.result_note or slot.result_hint)):
            slot.result_level = ''


def _simplify_by_distance(run, tris_of, discard, slot, options, tolerance,
                          extent, label):
    """The distance target's passes. run(target_tris, tolerance, options)
    is one simplification; tris_of and discard read and drop its result.
    Prune empties a level whose every part is under the tolerance: built
    again without it, down to the smallest shape it collapses to. Over Max
    Triangles: built again to that count with the error allowed up to the
    whole object, as the Tris target's 1.0. Returns (result, capped)."""
    try:
        res = run(0, tolerance, options)
    except mesh_ops.SimplifiedAway:
        if not options & MESHOPT_PRUNE:
            raise
        print(f"[LOD Generator] {label}: every part is under the distance "
              f"tolerance - built again without Prune")
        options &= ~MESHOPT_PRUNE
        res = run(0, tolerance, options)
    cap = slot.distance_max_tris
    if cap and tris_of(res) > cap:
        print(f"[LOD Generator] {label}: {tris_of(res)} triangles at the "
              f"distance, over Max Triangles - built again to {cap}")
        discard(res)
        return run(cap, max(tolerance, extent), options), True
    return res, False


RESULT_BOX_MARGIN = 58.0


LAYOUT_PANEL_INSET = 16.0


RESULT_HIGH = 1.02


RESULT_LOW = 0.90


STUCK_KEPT = 0.85


STUCK_LOD_SHARE = 0.25


GONE_SHARE = 0.005


STUCK_SHARE = 0.02


SHAPE_VOLUME_LOSS = 0.08


SHAPE_AXIS_LOSS = 0.03


def _stuck_materials(retention):
    """Materials that came out essentially untouched. A part that did not move
    at all explains a missed target better than the error limit does, and the
    switch that fixes it is a different one."""
    if not retention:
        return []
    total = sum(fed for _, fed, _ in retention)
    if total <= 0:
        return []
    stuck = [(nm, fed, out) for nm, fed, out in retention
             if out >= fed * STUCK_KEPT and fed >= total * STUCK_SHARE]
    return sorted(stuck, key=lambda r: -r[1])


def _gone_materials(retention):
    """Materials the LOD came out with none of. Worse than a stuck part - a
    whole thing is missing from the model - and free from the same table."""
    if not retention:
        return []
    total = sum(fed for _, fed, _ in retention)
    if total <= 0:
        return []
    gone = [(nm, fed) for nm, fed, out in retention
            if out == 0 and fed >= total * GONE_SHARE]
    return sorted(gone, key=lambda r: -r[1])


def _shape_warnings(shape, slot):
    """The collapse cost the shape, not only the count. Free from arrays the
    level already had, and purely diagnostic - no switch reads it. Volume
    comes back None on an open surface, so the box carries those alone."""
    if not shape:
        return []
    vol = shape.get('volume')
    axis = shape.get('axis') or 0.0
    unc = shape.get('uncertainty') or 0.0
    hit_vol = vol is not None and vol - 2.0 * unc >= SHAPE_VOLUME_LOSS
    hit_axis = axis >= SHAPE_AXIS_LOSS
    if not (hit_vol or hit_axis):
        return []
    lines = ["The silhouette collapsed: this level lost part of the model's volume." if hit_vol else 'The silhouette collapsed: this level is visibly smaller than the source.']
    nums = []
    if hit_vol:
        nums.append(ui_text.message('volume -{0:.0f}%', 100.0 * vol))
    if hit_axis:
        nums.append(ui_text.message('size -{0:.0f}%', 100.0 * axis))
    if nums:
        lines.append(ui_text.join(', ', nums))
    if slot.use_permissive:
        lines.append('Try Careful to keep the shape.')
    elif slot.result_status != 'HIGH':
        lines.append('Ask for more triangles at this level.')
    return lines


FOLD_NORMAL_WEIGHT = 0.05


FOLD_AREA_SHARE = 0.02


def _fold_warnings(report, slot):
    """Explain significant folded walls and suggest an available Light mode."""
    parts = report.get('folded_parts')
    if parts is not None:
        parts = [(name, share) for name, _, share in parts if share >= FOLD_AREA_SHARE]
        if not parts:
            return []
        where = ', '.join((f'{name} {100.0 * share:.0f}%' for name, share in parts[:3])) + (f' +{len(parts) - 3}' if len(parts) > 3 else '')
    else:
        share = report.get('fold_share') or 0.0
        if share < FOLD_AREA_SHARE:
            return []
        where = ui_text.message('{0} tris, {1:.0f}%', report.get('folds', 0), 100.0 * share)
    flat = report.get('flat', False)
    lines = ['Thin walls folded onto each other: dark faces, sharp edges.', where]
    scene_props = getattr(slot.id_data, 'lodgen_light_props', None)
    remesh = False
    if not slot.use_attributes:
        lines.append('Try a less aggressive Mode.')
    elif not flat and slot.normal_weight < FOLD_NORMAL_WEIGHT:
        lines.append('Try a less aggressive Mode.')
    return lines


def _transfer_warnings(notes):
    """Explain data that an available Light operation could not preserve."""
    lines = []
    if 'groups_failed' in notes:
        lines.append('Vertex groups were not transferred to this level.')
        lines.append('The transfer failed - see System Console.')
    if 'mask_missing' in notes:
        lines.append('The importance mask was not applied: its vertex group is missing or empty.')
    if 'uv_dropped' in notes:
        lines.extend(('A second UV map was dropped.', 'Turn on Multiple UV Channels to keep it.'))
    if 'decimate_failed' in notes:
        lines.append('Finish with Decimate failed - see System Console.')
    if 'normals_post_failed' in notes:
        lines.append('Normals were not recalculated - see System Console.')
    if 'normals_failed' in notes:
        lines.extend(('Source normals could not be written: this LOD is fully smooth.', 'To shade it, pick Normals: Recalculate + Sharp Loops.'))
    return lines


CHAR_PX_BAND = (3.0, 30.0)


CHAR_PX_FALLBACK = 7.0


def _wrapped_lines(text, width_px):
    """Split one already-translated line to fit width_px. blf measures the
    font actually in use, which matters because Cyrillic is markedly wider
    than Latin at the same character count - averaging over this very string
    picks the right width for whichever script it is in. The character
    estimate is the fallback for a context with no font loaded."""
    if width_px <= 0 or not text:
        return [text]
    per_char = 0.0
    try:
        import blf
        per_char = blf.dimensions(0, text)[0] / len(text)
    except Exception:
        pass
    if not CHAR_PX_BAND[0] <= per_char <= CHAR_PX_BAND[1]:
        scale = getattr(bpy.context.preferences.system, 'ui_scale', 1.0) or 1.0
        per_char = CHAR_PX_FALLBACK * scale
    return textwrap.wrap(text, max(8, int(width_px / per_char))) or [text]


def _draw_wrapped(col, text, width_px, icon='NONE'):
    """Translate first, then wrap: wrapping the English would leave the
    pieces out of translations.py and the localised text would never show.
    BLANK1 keeps the continuation lines under the first one's text."""
    for i, line in enumerate(
            _wrapped_lines(ui_text.render(text), width_px)):
        col.label(text=line, translate=False,
                  icon=icon if i == 0 else ('BLANK1' if icon != 'NONE' else 'NONE'))


def _stuck_lod_share(stuck, retention):
    """What the stuck parts take of the finished LOD. Their share of the
    source is not the point - the cost is that the rest of the mesh had to be
    cut harder to pay for them."""
    out_all = sum(out for _, _, out in retention)
    if out_all <= 0:
        return 0.0
    return sum(out for _, _, out in stuck) / out_all


def _open_locks(slot):
    """(Permissive still off, open edges still locked). Dilate Borders runs
    with the lock off whatever the switch says, as the panel shows."""
    return (not slot.use_permissive, slot.lock_border and True)


def _diagnose_result(slot, props, base, requested, achieved, result_error, report=None, by_pixel=False):
    """Record what the last generation produced and, when that is not what was
    asked for, why. Reason and hint are fixed whole sentences carrying no
    numbers, so translations.py can hold them; the numbers are drawn on their
    own line. by_pixel: the distance target bound the level, not Max
    Triangles."""
    slot.result_for = base
    slot.result_requested = requested
    slot.result_tris = achieved
    slot.result_reason = ''
    slot.result_hint = ''
    slot.result_note = ''
    slot.result_level = ''
    slot.result_warnings = ''
    retention = (report or {}).get('retention')
    notes = (report or {}).get('notes') or []
    shape = (report or {}).get('shape')
    stuck = _stuck_materials(retention)
    if requested <= 0:
        slot.result_status = ''
        return
    if achieved > requested * RESULT_HIGH:
        slot.result_status = 'HIGH'
        slot.result_level = 'ERROR'
        if props.coincident_note and (not drop_duplicates_enabled()):
            slot.result_reason = 'Coincident duplicate faces cannot collapse.'
            slot.result_hint = 'Turn on Drop Duplicated Faces in Preferences.'
        elif props.unwrapped_uv_note and (not skip_unwrapped_uv_enabled()):
            slot.result_reason = 'A UV map that was never unwrapped locks the mesh.'
            slot.result_hint = 'Turn on Ignore Unwrapped UV Maps in Preferences.'
        elif slot.use_attributes and props.blocking_uv_note and (props.blocking_uv_lever == 'multi_uv'):
            slot.result_reason = 'UV map blocks simplification'
            slot.result_hint = 'Turn off Multiple UV Channels to keep only the active map.'
        elif stuck:
            slot.result_reason = 'Part of the mesh did not simplify at all.'
            slot.result_hint = _lock_hint(slot) or ('Try a more aggressive Mode.' if not slot.use_prune else 'Every switch is already set: this is as far as it collapses.')
            slot.result_note = ', '.join((f'{nm} {100.0 * out / fed:.0f}%' for nm, fed, out in stuck[:3]))
        elif slot.target_error > 0.0 and result_error >= slot.target_error * 0.95:
            slot.result_reason = 'Stopped at the error limit, not on geometry.'
            can_raise = slot.target_error < TARGET_ERROR_MAX
            if can_raise or any(_open_locks(slot)):
                slot.result_hint = _unlock_hint(slot, raise_error=can_raise)
            elif not slot.use_prune:
                slot.result_hint = 'Try a more aggressive Mode.'
            else:
                slot.result_hint = 'Every switch is already set: this is as far as it collapses.'
        else:
            slot.result_reason = 'Stopped on geometry: vertices are locked where seams meet.'
            if any(_open_locks(slot)):
                slot.result_hint = _unlock_hint(slot)
            elif slot.protect_uv_seams:
                slot.result_hint = 'Try Very Aggressive without Decimate.' if _decimate_finish_on(slot) else 'Try Very Aggressive without Decimate.'
            elif slot.protect_material_borders:
                slot.result_hint = 'Try a more aggressive Mode.'
            elif not slot.use_prune:
                slot.result_hint = 'Try a more aggressive Mode.'
            else:
                slot.result_hint = 'Every switch is already set: this is as far as it collapses.'
    elif achieved < requested * RESULT_LOW:
        slot.result_status = 'LOW'
        if slot.use_prune or slot.preprune_threshold > 0.0:
            slot.result_reason = 'Prune removed whole disconnected parts.'
            slot.result_hint = _prune_keep_hint(slot, low=True)
        else:
            slot.result_reason = 'Simplification went below the target.'
    else:
        slot.result_status = 'OK'
        if stuck and _stuck_lod_share(stuck, retention) >= STUCK_LOD_SHARE:
            out_all = sum((out for _, _, out in retention))
            slot.result_level = 'INFO'
            slot.result_reason = 'Parts that never simplified fill much of this LOD.'
            slot.result_hint = _lock_hint(slot)
            slot.result_note = ui_text.message('{0} of the LOD', ', '.join((f'{nm} {100.0 * out / out_all:.0f}%' for nm, _, out in stuck[:2])))
    warn = []
    gone = _gone_materials(retention)
    if gone:
        warn.append('A whole part is missing from this LOD.')
        warn.append(', '.join((nm for nm, _ in gone[:3])))
        fix = 'Under a pixel at this distance.' if by_pixel else _prune_keep_hint(slot, slot.result_status == 'LOW') if slot.use_prune or slot.preprune_threshold > 0.0 else _keep_parts_hint(slot)
        if fix and fix != slot.result_hint:
            warn.append(fix)
    shape_lines = [] if by_pixel else _shape_warnings(shape, slot)
    warn += shape_lines
    warn += [line for line in _fold_warnings(report or {}, slot) if line not in shape_lines]
    warn += _transfer_warnings(notes)
    slot.result_warnings = '\n'.join(warn[:8])
    if warn and (not slot.result_level):
        slot.result_level = 'INFO'


def generate_one_lod(context, lod0, base, i, slot, props, source_scan=None, name=None):
    """Generate one level from lod_0; restore the existing level if generation fails."""
    name = name or lod_name(base, i)
    existing = bpy.data.objects.get(name)
    if not _can_replace_level(existing, lod0):
        print(f"[LOD Generator] {name} belongs to another object; keeping it")
        _mark_failed(slot, base)
        return None, 0, 0, 0.0
    if existing is lod0:
        print(f'[LOD Generator] LOD {i} failed: {name} is the source of this generation, not replaced')
        _mark_failed(slot, base)
        return (None, 0, 0, 0.0)
    if existing is not None:
        existing.name = _parking_name()
    distance = slot.target_mode == 'DISTANCE'
    ratio = 0.0 if distance else slot.percent / 100.0
    target_tris = slot.target_tris if slot.target_mode == 'TRIANGLES' else 0
    mpu = metres_per_unit(context, lod0)
    options = _level_options(slot, props)
    settings = _level_settings(slot, props, i)

    def run(tris, tolerance, opts):
        return simplify_object(context, lod0, ratio, slot.target_error, opts, slot.use_attributes, slot.normal_weight, slot.uv_weight, name, *merge_settings(), source_scan=source_scan, target_tris=tris, tolerance=tolerance, **settings)
    capped = False
    try:
        if distance:
            tolerance = max(0.0, pixel_size(slot.target_distance)) / mpu
            (obj, before, after, result_error, report), capped = _simplify_by_distance(run, lambda r: r[2], lambda r: _discard_lod(r[0]), slot, options, tolerance, local_extent(lod0), name)
        else:
            try:
                obj, before, after, result_error, report = run(target_tris, None, options)
            except mesh_ops.SimplifiedAway:
                if not options & MESHOPT_PRUNE:
                    raise
                print(f'[LOD Generator] {name}: Prune removed everything - built again without Prune')
                options &= ~MESHOPT_PRUNE
                obj, before, after, result_error, report = run(target_tris, None, options)
    except Exception as exc:
        print(f'[LOD Generator] LOD {i} failed: {exc}')
        traceback.print_exc()
        if existing is not None:
            existing.name = name
        _mark_failed(slot, base, under_pixel=distance and isinstance(exc, mesh_ops.SimplifiedAway))
        return (None, 0, 0, 0.0)
    if lod0.get("lodgen_omitted_levels", 0) & (1 << i):
        lod0["lodgen_omitted_levels"] &= ~(1 << i)
    if existing is not None:
        msfs_data.copy_settings(existing, obj)
        msfs_data.replace_references(existing, obj)
        detach_children(existing, obj)
        _discard_lod(existing)
    total_error = result_error
    obj['lodgen_error'] = total_error
    absolute = distance or options & MESHOPT_ERROR_ABSOLUTE
    obj[LODGEN_ERROR_M] = result_error * mpu * (1.0 if absolute else local_extent(lod0))
    if distance:
        requested = slot.distance_max_tris if capped else after
    elif target_tris:
        requested = target_tris
    else:
        requested = max(1, int(round(before * slot.percent / 100.0)))
    _diagnose_result(slot, props, base, requested, after, 0.0 if distance else result_error, report, by_pixel=distance and (not capped))
    return (obj, before, after, total_error)


def together_blockers(props):
    """[(slot field, levels using it)] for every pass that builds vertices of
    its own - Sloppy, Voxel Remesh, the Decimate finish - and so cannot be
    cut back into the parts."""
    out = []
    for field in TOGETHER_BLOCKERS:
        levels = [i for i in range(1, props.lod_count + 1)
                  if (_decimate_finish_on(getattr(props, f"lod_{i}"))
                      if field == "use_decimate_finish"
                      else getattr(getattr(props, f"lod_{i}"), field))]
        if levels:
            out.append((field, levels))
    return out


def together_blocked(props):
    return bool(together_blockers(props))


def together_sources(context, obj, scope):
    """The meshes simplified with obj as one asset, obj's own first. TREE:
    everything under obj's topmost parent (the armature of a rig, the Empty
    of a vehicle); CHILDREN: obj and what hangs below it. A source parked by
    Don't Touch Original stands for its lod_0 copy; other LOD levels,
    stand-ins and objects outside the view layer (not evaluated) are left
    out."""
    if obj is None:
        return []
    m = match_lod_name(obj.name)
    if m and m.group(2) != '0':
        obj = bpy.data.objects.get(lod_name(m.group(1), 0)) or obj
    copies = {}
    for o in bpy.data.objects:
        marked = o.get(LODGEN_COPY_OF)
        if isinstance(marked, str):
            copies[marked] = o
    # A lod_0 copy carries none of the original's children: walk from the
    # original it was made of.
    start = obj
    marked = obj.get(LODGEN_COPY_OF)
    if isinstance(marked, str) and marked in bpy.data.objects:
        start = bpy.data.objects[marked]
    root = start
    if scope == 'TREE':
        while root.parent is not None:
            root = root.parent
    out, seen = [], set()
    for o in [obj, root, *root.children_recursive]:
        if o.type != 'MESH' or is_lod_placeholder(o):
            continue
        m = match_lod_name(o.name)
        if m and m.group(2) != '0':
            continue
        o = copies.get(o.name, o)
        if o.name in seen or not in_view_layer(context, o):
            continue
        seen.add(o.name)
        out.append(o)
    return out


def generate_lod_together(context, families, i, slot, props, scans):
    """generate_one_lod for every (base, lod0) in families at once, simplified
    as one mesh. The level's result box speaks for the whole asset and shows
    on every part. Returns (created objects, before, after, error), or None
    when the level failed - then no part has it."""
    owner = '\n'.join((base for base, _ in families))
    names, srcs, existing = ([], [], [])
    for base, lod0 in families:
        name = lod_name(base, i)
        old = bpy.data.objects.get(name)
        if not _can_replace_level(old, lod0):
            print(f"[LOD Generator] {name} belongs to another object; keeping it")
            _mark_failed(slot, owner)
            return None
        if old is lod0:
            print(f'[LOD Generator] LOD {i} failed: {name} is the source of this generation, not replaced')
            _mark_failed(slot, owner)
            return None
        names.append(name)
        srcs.append(lod0)
        existing.append(old)
    for old, name in zip(existing, names):
        if old is not None:
            old.name = _parking_name()
    distance = slot.target_mode == 'DISTANCE'
    ratio = 0.0 if distance else slot.percent / 100.0
    target_tris = slot.target_tris if slot.target_mode == 'TRIANGLES' else 0
    unit = context.scene.unit_settings.scale_length
    options = _level_options(slot, props)
    settings = _level_settings(slot, props, i)
    source_scans = [scans.get(base) for base, _ in families]

    def run(tris, tolerance, opts):
        return mesh_ops.simplify_objects_together(context, srcs, names, ratio, slot.target_error, opts, slot.use_attributes, slot.normal_weight, slot.uv_weight, *merge_settings(), source_scans=source_scans, target_tris=tris, uv_by_order=uv_by_order_enabled(), tolerance=tolerance, **settings)

    def tris_of(res):
        return sum((r[2] for r in res[0] if r is not None))

    def discard(res):
        for r in res[0]:
            if r is not None and r[0] is not None:
                _discard_lod(r[0])
    capped = False
    try:
        if distance:
            tolerance = max(0.0, pixel_size(slot.target_distance)) / unit
            (results, result_error, report), capped = _simplify_by_distance(run, tris_of, discard, slot, options, tolerance, world_extent(srcs), names[0])
        else:
            results, result_error, report = run(target_tris, None, options)
    except Exception as exc:
        print(f'[LOD Generator] LOD {i} failed: {exc}')
        traceback.print_exc()
        for old, name in zip(existing, names):
            if old is not None:
                old.name = name
        _mark_failed(slot, owner, under_pixel=distance and isinstance(exc, mesh_ops.SimplifiedAway))
        return None
    omitted = report.get("omitted_parts", ())
    for k, (_, source) in enumerate(families):
        mask = source.get("lodgen_omitted_levels", 0)
        updated = mask | (1 << i) if k in omitted else mask & ~(1 << i)
        if updated != mask:
            source["lodgen_omitted_levels"] = updated
    for old, res in zip(existing, results):
        if old is not None:
            if res is not None and res[0] is not None:
                msfs_data.copy_settings(old, res[0])
                msfs_data.replace_references(old, res[0])
            detach_children(old, res[0] if res else None)
            _discard_lod(old)
    absolute = distance or options & MESHOPT_ERROR_ABSOLUTE
    own_m = result_error * unit * (1.0 if absolute else world_extent(srcs))
    created, before, after = ([], 0, 0)
    for res in results:
        if res is None:
            continue
        obj, b, a, _ = res
        before += b
        after += a
        if obj is None:
            continue
        obj['lodgen_error'] = result_error
        obj[LODGEN_ERROR_M] = own_m
        created.append(obj)
    if distance:
        requested = slot.distance_max_tris if capped else after
    elif target_tris:
        requested = target_tris
    else:
        requested = max(1, int(round(before * slot.percent / 100.0)))
    _diagnose_result(slot, props, owner, requested, after, 0.0 if distance else result_error, report, by_pixel=distance and (not capped))
    return (created, before, after, result_error)


def run_together(op, context, props, parts, levels, editing):
    """run_together_iter straight through: the operator's result."""
    return _drain(run_together_iter(op, context, props, parts, levels, editing))


def _drain(steps):
    """Runs a generation generator to its end: its return value."""
    while True:
        try:
            next(steps)
        except StopIteration as stop:
            return stop.value


def run_together_iter(op, context, props, parts, levels, editing):
    """The generate buttons with the hierarchy's meshes simplified as one
    asset. parts from together_sources, the active object's own first.
    Yields the share done after the scans and after each level; op._stop_asked
    (Esc) ends it before the next level, the built ones kept."""
    levels = list(levels)
    steps = len(levels) + 1
    _begin_run(None if len(levels) >= props.lod_count else levels)
    families, seen = ([], set())
    for part in parts:
        base, lod0 = resolve_lod0(part)
        if lod0.name not in seen:
            seen.add(lod0.name)
            families.append((base, lod0))
    bases = [base for base, _ in families]
    _publish_rename_note(props, bases)
    editing = follow_rename(editing, families[0][1])
    op._editing = editing
    for _, lod0 in families:
        optimize_lod0(props, lod0)
    scans = {}
    for base, lod0 in reversed(families):
        scans[base] = source_scan(props, base, lod0)
    created, done, failed, stopped = ([], [], [], [])
    for k, i in enumerate(levels):
        if getattr(op, '_stop_asked', False):
            stopped = levels[k:]
            break
        slot = getattr(props, f'lod_{i}')
        res = generate_lod_together(context, families, i, slot, props, scans)
        if res is None:
            failed.append(i)
        else:
            objs, before, after, err = res
            created += objs
            done.append((i, before, after, err))
        yield ((k + 2) / steps)
    if not created:
        resume_edit_mode(context, editing)
        op.report({'WARNING'} if stopped else {'ERROR'}, ui_text.render('Stopped before the first LOD.' if stopped else 'No LODs were generated.'))
        return {'CANCELLED'}
    copy_switch_distances(props, bases[0], [i for i, *_ in done])
    missing, _moved = mirror_lod_hierarchy(context)
    props.hierarchy_note = _hierarchy_note(missing)
    props.hierarchy_note_for = '\n'.join(bases)
    for o in created:
        if in_view_layer(context, o):
            o.select_set(True)
    context.view_layer.objects.active = created[0]
    check_lod_order(props, bases)
    summary = ui_text.join(', ', (ui_text.message('LOD {0} ({1}->{2} tris, err {3:.4f})', i, b, a, e) for i, b, a, e in done))
    if stopped:
        op.report({'WARNING'}, ui_text.render(ui_text.message('Stopped: LOD {0} not regenerated. {1} parts together: {2}', ', '.join((str(i) for i in stopped)), len(families), summary)))
    elif failed:
        op.report({'WARNING'}, ui_text.render(ui_text.message('LOD {0} not generated - see System Console. {1} parts together: {2}', ', '.join((str(i) for i in failed)), len(families), summary)))
    else:
        op.report({'INFO'}, ui_text.render(ui_text.message('{0} parts together: {1}', len(families), summary)))
    resume_edit_mode(context, editing)
    return {'FINISHED'}


def together_parts(context, props):
    """Parts for the generate buttons, or None when the switch does not apply
    and the active object is generated on its own."""
    if not props.simplify_together or together_blocked(props):
        return None
    parts = together_sources(context, lod_subject(context.active_object),
                             props.together_scope)
    return parts if len(parts) > 1 else None


def _store_update_result(data):
    """Main thread, called by update_check's timer. Every field is treated as
    untrusted text: it comes off the network."""
    try:
        prefs = bpy.context.preferences.addons[__name__].preferences
    except Exception:
        return
    prefs.last_update_check = str(int(time.time()))
    if not isinstance(data, dict):
        return
    # Drawn and linked from the add-on's own UI, so only what parses: the
    # number re-written from its parts (no trailing text), and a link that
    # stays on the product site - anything else opens the site's front page.
    parsed = update_check.parse_version(str(data.get("version", ""))[:32])
    prefs.latest_version = ".".join(str(n) for n in parsed) if parsed else ""
    url = str(data.get("url", ""))[:400]
    prefs.latest_url = url if update_check.is_site_url(url) else URL_WEBSITE


def run_update_check(force=False):
    """False when nothing was started: switched off, checked recently, or one
    is already in flight."""
    try:
        prefs = bpy.context.preferences.addons[__name__].preferences
    except Exception:
        return False
    if not force:
        if not prefs.check_updates:
            return False
        try:
            last = float(prefs.last_update_check or 0)
        except ValueError:
            last = 0.0
        if time.time() - last < update_check.CHECK_INTERVAL_DAYS * 86400:
            return False
    return update_check.start(update_check.VERSION_URL, _store_update_result)


def _deferred_update_check():
    """Off the register() path: a network call must never delay start-up."""
    run_update_check()
    return None


def update_available(prefs):
    return update_check.is_newer(prefs.latest_version, VERSION)


def new_source_scan(lod0, me):
    """Fingerprint of the mesh both scans run on (me, lod0 evaluated), so
    simplify_object can tell whether their results apply to what it is about
    to simplify. "mesh" is lod0's own data, which _drop_stale_scans watches."""
    return {"fingerprint": mesh_ops.mesh_fingerprint(me),
            "mesh": lod0.data.name, "keep": None, "no_duplicates": False,
            "unwrapped": None, "coincident_note": "", "unwrapped_note": "",
            "uv_found": [],
            "checked": (check_duplicates_enabled(), check_unwrapped_uv_enabled())}


_SOURCE_SCANS = {}


_SOURCE_SCANS_MAX = 8


_SOURCE_CHECK_RESULTS = {}


def optimize_lod0(props, lod0):
    """lod_0 is the user's own object, not something we build, so the switch
    has to reach it separately or the heaviest mesh of the family ships in
    whatever order it happened to have. Runs before the scan: reordering
    afterwards would drop the entry that was just cached. Writes nothing when
    the mesh is already in order, which is what keeps a second press free."""
    if not props.gpu_optimize or lod0 is None or lod0.type != 'MESH':
        return
    try:
        if mesh_ops.reorder_object_for_gpu(lod0):
            print(f"[LOD Generator] {lod0.name} reordered for GPU")
    except Exception as exc:
        print(f"[LOD Generator] GPU order optimization skipped on "
              f"{lod0.name}: {exc}")


def source_scan(props, base, lod0):
    """Cache source checks for the evaluated mesh used by Light generation."""
    rest = bool(False)
    mute = bool(False)
    with mesh_ops.evaluated_source(bpy.context, lod0) as me:
        scan = _source_scan(props, base, lod0, me)
    scan['evaluated_as'] = (lod0.name, rest, mute)
    unwrapped = [name for name, default in scan['uv_found'] if default]
    _SOURCE_CHECK_RESULTS[lod0.name] = dict(object=lod0.name, uv_checked=bool(scan['checked'][1]), uv_maps=list(scan['uv_names']), active_uv=scan['uv_active'], unwrapped_uv=unwrapped, blocking_uv=[name for name, default in scan['uv_found'] if not default], ignored_uv=unwrapped if skip_unwrapped_uv_enabled() else [])
    return scan


def _source_scan(props, base, lod0, me):
    scan = _SOURCE_SCANS.get(lod0.name)
    fresh = new_source_scan(lod0, me)
    # "checked" is in the key: turning a check back on must rescan, or the
    # entry stored while it was off would answer for it.
    if scan is not None and all(
            scan.get(k) == fresh[k]
            for k in ("fingerprint", "mesh", "checked")):
        props.coincident_for = base
        props.coincident_note = scan["coincident_note"]
        scan["unwrapped_note"] = _publish_uv_notes(props, scan, me)
        return scan
    scan = fresh
    if scan["checked"][0]:
        scan["coincident_note"] = scan_coincident(props, base, lod0, scan, me)
    else:
        props.coincident_for = base
        props.coincident_note = ""
    if scan["checked"][1]:
        scan_unwrapped_uv(props, base, lod0, scan, me)
    scan["unwrapped_note"] = _publish_uv_notes(props, scan, me)
    _SOURCE_SCANS[lod0.name] = scan
    while len(_SOURCE_SCANS) > _SOURCE_SCANS_MAX:
        del _SOURCE_SCANS[next(iter(_SOURCE_SCANS))]
    return scan


def scan_coincident(props, base, lod0, scan=None, me=None):
    """Run on lod_0 at generation time and cache on props; the panel only
    reads. Keyed on base, not on lod0.name: under Don't Touch Original lod0
    is a copy named after base. Returns a one-line summary or "".
    Failure is non-fatal - a warning must never take a generation down."""
    props.coincident_for = base
    try:
        found = mesh_ops.find_coincident_faces(me if me is not None else lod0.data)
    except Exception as exc:
        print(f'[LOD Generator] coincident-surface scan failed on {lod0.name}: {exc}')
        props.coincident_note = ''
        return ''
    if not found:
        if scan is not None:
            scan['no_duplicates'] = True
        props.coincident_note = ''
        return ''
    if scan is not None:
        scan['keep'] = found['keep']
    note = ui_text.message('{0} / {1} tris in {2} spots', found['triangles'], found['total'], found['places'])
    props.coincident_note = note
    print(f"[LOD Generator] {lod0.name}: {ui_text.render(note)}. Materials: {', '.join(found['materials'])}. Vertices shared by both copies classify as Kind_Locked - these faces do not collapse at any ratio without Permissive.")
    return note


def scan_unwrapped_uv(props, base, lod0, scan=None, me=None):
    """Cached alongside scan_coincident, same rules. Covers every map,
    carried or not, so the cache holds whatever Multiple UV Channels says;
    _publish_uv_notes turns it into the panel notes each press. Returns
    [(name, default)]: default maps can be dropped, the rest block but carry
    real coordinates and are only reported."""
    props.coincident_for = base
    try:
        found = mesh_ops.find_unwrapped_uv_layers(me if me is not None else lod0.data)
    except Exception as exc:
        print(f"[LOD Generator] UV scan failed on {lod0.name}: {exc}")
        found = []
    if scan is not None:
        scan["unwrapped"] = frozenset(f["name"] for f in found if f["default"])
        scan["uv_found"] = [(f["name"], f["default"]) for f in found]
    for f in found:
        print(f"[LOD Generator] {lod0.name}: UV map '{f['name']}' locks "
              f"{100 * f['locked']:.0f}% of vertices with 3+ UVs. "
              + ("Never unwrapped - Blender's own per-face fill."
                 if f["default"] else
                 "Its coordinates are real, so it is reported only."))
    return [(f["name"], f["default"]) for f in found]


def _publish_uv_notes(props, scan, me):
    """Notes name only the maps this press carries (every map with Multiple
    UV Channels, else the active one): a map left behind neither blocks nor
    comes back on the LOD. Rewritten on a cache hit too, or the panel keeps
    the previous family's blocking note. Returns the unwrapped note."""
    active = me.uv_layers.active
    active_name = active.name if active is not None else None
    # Consumers of this generation's scan (including the scripting API)
    # need the evaluated layer names, not the unevaluated source's layers.
    scan["uv_names"] = [l.name for l in me.uv_layers]
    scan["uv_active"] = active_name
    carried = ({l.name for l in me.uv_layers} if props.use_multi_uv
               else {active_name})
    found = [(n, d) for n, d in scan.get("uv_found", ()) if n in carried]
    blocking = [n for n, d in found if not d]
    props.blocking_uv_note = ", ".join(blocking)
    props.blocking_uv_lever = ("multi_uv" if blocking and props.use_multi_uv
                               and active_name not in blocking else "")
    props.unwrapped_uv_note = ", ".join(n for n, d in found if d)
    return props.unwrapped_uv_note


def _redraw_ui(context):
    """Every sidebar, so the Generate button repaints wherever it is shown."""
    wm = getattr(context, "window_manager", None) or bpy.context.window_manager
    for window in wm.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def _draw_level_actions(layout, context, *, separator=False):
    slot = getattr(context, "simplyfive_light_chain_slot", None)
    if slot is None:
        return
    props = context.scene.lodgen_light_props
    index = _slot_index(props, slot)
    if props.lod_count > 1 and 1 <= index <= props.lod_count:
        if separator:
            layout.separator()
        label = translations.pgettext_iface("Remove LOD %d from Chain") % index
        layout.operator("lodgenlight.remove_level", text=label, translate=False,
                        icon='TRASH').lod_index = index


def _draw_level_context_menu(self, context):
    _draw_level_actions(self.layout, context, separator=True)


_LEVEL_TITLE_SHARE = 0.35


def _level_title_text(context, base, index, has_gpu_mark):
    """Shorten the base in the middle so the identifying suffix stays visible."""
    import blf
    name = lod_name(base, index)
    region = context.region
    if region is None:
        return name
    # View coordinates include the user's sidebar zoom. The card margins,
    # button padding and optional tick use Blender's scaled UI units.
    view = region.view2d
    width = view.region_to_view(region.width, 0)[0] - view.region_to_view(0, 0)[0]
    scale = context.preferences.system.ui_scale or 1.0
    available = ((width - 62 * scale) * _LEVEL_TITLE_SHARE
                 - (20 + 20 * has_gpu_mark) * scale)
    if blf.dimensions(0, name)[0] <= available:
        return name
    tail = "…" + name[len(base):]
    if blf.dimensions(0, tail)[0] > available:
        return f"LOD {index}"
    lo, hi = 0, len(base)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if blf.dimensions(0, base[:mid] + tail)[0] <= available:
            lo = mid
        else:
            hi = mid - 1
    return base[:lo] + tail


def _level_header_controls(layout, context, props, base, index, obj):
    # A menu asks for the full object name when Blender sizes a plain row.
    # Clip the name inside its own column before laying out the target controls.
    header = layout.split(factor=_LEVEL_TITLE_SHARE, align=True)
    title = header.row(align=True)
    caption = title.row(align=True)
    has_gpu_mark = draw_gpu_done(title, obj)
    name = _level_title_text(context, base, index, has_gpu_mark)
    if 1 < props.lod_count and index <= props.lod_count:
        caption.emboss = 'NONE'
        caption.menu("LODGENLIGHT_MT_level_actions", text=name, translate=False)
    else:
        caption.label(text=name, translate=False)
    return header.row(align=True)


LODGEN_REMESH_OF = "lodgen_remesh_of"


def gpu_order_target(context, base, family=None):
    """The object the lod_0 row names: the family's zero level, or the active
    mesh that is about to become it. Never resolve_lod0 - this path must not
    rename or copy anything."""
    lod0 = (family if family is not None else find_lod_family(base)).get(0)
    if lod0 is not None:
        return lod0
    obj = lod_subject(context.active_object)
    return obj if obj is not None and obj.type == 'MESH' else None


def draw_gpu_done(row, obj):
    """Greyed tick on a mesh this add-on put into GPU order. A fact about the
    mesh, so the switch does not gate it: a mesh never optimized carries no
    mark and draws nothing. An ID property and two counts - fine in draw()."""
    if obj is None or obj.type != 'MESH' or not mesh_ops.is_gpu_ordered(obj.data):
        return False
    done = row.row()
    done.enabled = False
    done.label(text="", icon='CHECKMARK', text_ctxt=translations.CONTEXT)
    return True


def can_optimize_lod0(context, lod0):
    """The Optimize gate, shared by the button and the operator's poll: the
    button alone left F3 and scripts free to reorder the user's original under
    Don't Touch Original."""
    props = context.scene.lodgen_light_props
    return (props.gpu_optimize and not keep_original_enabled()
            and native_build.has_gpu_optimize()
            and lod0 is not None and lod0.type == 'MESH')


def draw_gpu_order_state(row, context, base, family):
    """Optimize for GPU reaches lod_0 only through a generation, so a source
    nobody is regenerating has no way to get there. The button is gated, the
    tick is not: no button with the switch off (a question nobody asked), and
    none under Don't Touch Original - the level to reorder there is the copy,
    which does not exist until Generate makes it."""
    lod0 = gpu_order_target(context, base, family)
    if draw_gpu_done(row, lod0):
        return
    if not can_optimize_lod0(context, lod0):
        return
    row.operator("lodgenlight.optimize_lod0", text="Optimize", icon='SORTSIZE', text_ctxt=translations.CONTEXT)


def _optimize_target(context, obj):
    m = match_lod_name(obj.name)
    return gpu_order_target(context, m.group(1) if m else obj.name)


NOTICE_HEAD_WIDTH = 50.0


def careful_reduction_warning(slot, source):
    """Cheap settings-only advice before Generate; never evaluate modifiers."""
    if slot.simplify_mode != 'CAREFUL' or not slot.lock_border or False or False or False:
        return False
    if slot.target_mode == 'PERCENT':
        return slot.percent < 50.0
    if slot.target_mode == 'TRIANGLES' and source is not None and (source.type == 'MESH'):
        if any((m.show_viewport for m in source.modifiers)):
            return False
        return 0 < slot.target_tris * 2 < mesh_tri_count(source.data)
    return False


def draw_careful_reduction_warning(layout, context, slot, source, base, index):
    if not careful_reduction_warning(slot, source):
        return
    text = ("Below 50%, Lock Open Edges can spend much of the triangle budget "
            "on open borders, leaving less for the rest of the shape.")
    standard = get_mode_preset('STANDARD')
    hint = ("Turn off Lock Open Edges, or switch to Standard."
            if standard and not standard['lock_border'] else "Turn off Lock Open Edges.")
    region = getattr(context, "region", None)
    width = region.width - RESULT_BOX_MARGIN - LAYOUT_PANEL_INSET if region else 0.0
    target = slot.percent if slot.target_mode == 'PERCENT' else slot.target_tris
    body = notice_box(layout, f"careful_reduction_{index}", base,
                      f"{slot.target_mode}|{target}", "Strong reduction", 'INFO', width)
    if body is not None:
        tr = translations.pgettext_iface
        body = body.column(align=True)
        _draw_wrapped(body, tr(text), width - LAYOUT_PANEL_INSET)
        _draw_wrapped(body, tr(hint), width - LAYOUT_PANEL_INSET)


def notice_box(layout, kind, base, text, title, icon, width=0.0):
    """A notice in its own box, folded by Blender's own layout panel - a
    click anywhere on its title strip - and closed by the X on that strip.
    Returns the body to fill, or None while folded or closed. width > 0
    wraps the title, translated first; what does not fit the strip opens
    the body."""
    key = f"{kind}|{base}|{text}"
    if key in _dismissed_notes:
        return None
    title = translations.pgettext_iface(title)
    lines = (_wrapped_lines(title, width - NOTICE_HEAD_WIDTH)
             if width > 0.0 else None) or [title]
    header, body = layout.box().panel(f"lodgen_note_{kind}",
                                      default_closed=False)
    header.label(text=lines[0], icon=icon, translate=False)
    header.operator("lodgenlight.dismiss_note", text="", icon='X',
                    emboss=False, text_ctxt=translations.CONTEXT).key = key
    if body is None:
        return None
    for line in lines[1:]:
        body.label(text=line, translate=False, icon='BLANK1')
    return body


def panel_materials(context, obj, props):
    """Materials the Remove Materials list offers: the active object's, or
    every part's when the hierarchy is simplified together. Slot order, each
    once; empty slots and linked (uneditable) materials skipped."""
    sources = (together_sources(context, obj, props.together_scope)
               if props.simplify_together and not together_blocked(props)
               else [obj])
    out, seen = [], set()
    for src in sources:
        for slot in src.material_slots:
            mat = slot.material
            if mat is None or mat.library is not None or mat.name in seen:
                continue
            seen.add(mat.name)
            out.append(mat)
    return out


def draw_remove_materials(layout, context, obj, props):
    mats = panel_materials(context, obj, props)
    if not mats:
        return
    # A light button, not a box: a box draws as dark as the LOD slots above
    # and the fold read as one more of their settings.
    # the gap inside an aligned column: one panel spacing + 0.5 instead of
    # spacing + separator + spacing, half the old one (his call)
    top = layout.column(align=True)
    top.separator(factor=0.5)
    head = top.row(align=True)
    marked = sum(1 for m in mats if m.lodgen_light_remove_from != 'KEEP')
    # A material marked: the fold reads red and pressed, alert + depress
    # (his call) - a button, since a toggle shows pressed only while open.
    # Open or folded is the triangle's to say.
    fold = head.row(align=True)
    fold.alert = bool(marked)
    fold.operator("lodgenlight.remove_materials_open", text="Remove Materials",
                  icon='TRIA_DOWN' if props.show_remove_materials else 'TRIA_RIGHT',
                  depress=props.show_remove_materials or bool(marked), text_ctxt=translations.CONTEXT)
    # Folded, the panel still says something is being taken out.
    if marked:
        cell = head.row(align=True)
        cell.alert = True       # red: a label has no yellow (his call: yellow, else red)
        cell.ui_units_x = 2.5
        cell.label(text=str(marked), icon='TRASH', translate=False)
    if not props.show_remove_materials:
        return
    col = layout.column(align=True)
    for mat in mats:
        row = col.row(align=True)
        row.label(text=mat.name, icon_value=layout.icon(mat), translate=False)
        cell = row.row(align=True)
        cell.ui_units_x = 5.5
        cell.prop(mat, "lodgen_light_remove_from", text="", text_ctxt=translations.CONTEXT)


def copy_switch_distances(props, base, levels):
    """A level built for a distance (m) switches there: its target goes into
    Switch by Viewport Distance's field. A copy - the field edits only the
    switch point; % / Tris levels keep theirs."""
    for i in levels:
        slot = getattr(props, f'lod_{i}', None)
        if slot is not None and 1 <= i <= MAX_LODS and (slot.target_mode == 'DISTANCE'):
            props.lod_switch_distances[i - 1] = slot.target_distance / props.id_data.unit_settings.scale_length


def _slot_index(props, slot):
    """Find the Light LOD index for the button context menu."""
    if props is None or slot is None:
        return 0
    ptr = slot.as_pointer()
    for i in range(1, MAX_LODS + 1):
        s = getattr(props, f'lod_{i}', None)
        if s is not None and s.as_pointer() == ptr:
            return i
    return 0


IMPOSTOR_SRC = "lodgen_impostor_src"     # on an impostor: its sources' names, one a line


def draw_generate_button(layout):
    """Same height as the queue's own run button. Blue to stand out from the
    settings; a progress bar while a run is going."""
    run = _real(layout).row(align=True)
    run.scale_y = 1.8
    if _generate_busy and _GEN_JOB["kind"] == 'LOD':
        _draw_gen_progress(run)
        return
    run.operator("lodgenlight.generate", icon='MOD_DECIM', depress=True)


def _draw_gen_progress(run):
    """A running generation in its button's place: the bar filling with the
    share done, bright in the greyed panel (his call, as Bake)."""
    tr_ = translations.pgettext_iface
    share = _GEN_JOB["progress"]
    run.enabled = True
    run.progress(factor=share, type='BAR',
                 text=f"{tr_('Generating LODs')}  {share * 100:.0f}%  -  Esc")
    run.enabled = True


def draw_result_box(layout, context, slot, base, tag):
    """The level's result box. tag keys its closing: a level number, or
    "remesh" for the Remesh tab."""
    result_key = '|'.join((f'result{tag}', base, slot.result_status, str(slot.result_requested), str(slot.result_tris), slot.result_reason, slot.result_warnings))
    if slot.result_level and base in slot.result_for.split('\n') and (result_key not in _dismissed_notes):
        res = layout.box().column(align=True)
        res.alert = slot.result_level == 'ERROR'
        head, body = res.panel_prop(slot, 'show_result')
        head.label(text=ui_text.render('LOD not built' if slot.result_status == 'FAILED' else ui_text.message('{0} tris', slot.result_tris) if slot.target_mode == 'DISTANCE' and slot.result_requested == slot.result_tris else ui_text.message('{0} -> {1} tris', slot.result_requested, slot.result_tris)), icon='ERROR' if slot.result_level == 'ERROR' else 'INFO', translate=False)
        close = head.row()
        close.alert = False
        close.operator('lodgenlight.dismiss_note', text='', icon='X', emboss=False, text_ctxt=translations.CONTEXT).key = result_key
        region = getattr(context, 'region', None)
        avail = region.width - RESULT_BOX_MARGIN - LAYOUT_PANEL_INSET if region else 0.0
        if body is not None:
            for text in (slot.result_reason, slot.result_note, slot.result_hint):
                if text:
                    _draw_wrapped(body, text, avail)
            for line in slot.result_warnings.split(chr(10)):
                if line:
                    _draw_wrapped(body, line, avail)


class _Greyed:
    """A layout whose every block and line comes out greyed, one by one: a
    greyed parent greys all it holds (enabled=True under it does not undo
    that) and a wrapping column changes the spacing. What draws on _real()
    of it stays bright - a running generation's progress bar (his call)."""
    _BLOCKS = {"row", "column", "box", "split", "grid_flow", "column_flow"}
    _LINES = {"prop", "label", "operator", "prop_search", "popover", "prop_enum",
              "menu", "prop_menu_enum", "operator_menu_enum", "prop_tabs_enum",
              "progress", "props_enum"}

    def __init__(self, layout):
        object.__setattr__(self, "_l", layout)

    def __getattr__(self, name):
        attr = getattr(self._l, name)
        if name in self._BLOCKS:
            def block(*args, **kw):
                sub = attr(*args, **kw)
                sub.enabled = False
                return _Locked(sub)     # a later `.enabled = True` of the caller's is dropped
            return block
        if name in self._LINES or name.startswith("template_"):
            def line(*args, **kw):
                row = self._l.row(align=True)
                row.enabled = False
                return getattr(row, name)(*args, **kw)
            return line
        return attr

    def __setattr__(self, name, value):
        setattr(self._l, name, value)


class _Locked:
    """A block _Greyed made: everything passes through but setting its
    enabled (the tab row sets enabled = not busy - True during a generation)."""

    def __init__(self, layout):
        object.__setattr__(self, "_l", layout)

    def __getattr__(self, name):
        return getattr(self._l, name)

    def __setattr__(self, name, value):
        if name != "enabled":
            setattr(self._l, name, value)


def _real(layout):
    return layout._l if isinstance(layout, _Greyed) else layout


bl_info = {
    "name": "SimplyFive Light (lod generator)",
    "author": "zloy_pingvin",
    "version": (1, 5, 0),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar (N-panel) > LODs",
    "description": (
        "Generate LOD meshes using meshoptimizer "
    ),
    "doc_url": "https://zloy-pingvin.github.io/SimplyFive-Light/docs.html",
    "category": "Mesh",
}


URL_MANUAL = "https://zloy-pingvin.github.io/SimplyFive-Light/docs.html"


URL_WEBSITE = "https://zloy-pingvin.github.io/SimplyFive-Light/index.html"
URL_TELEGRAM = "https://t.me/zloytux"


MAX_LODS = 5


TARGET_ERROR_MAX = 1.0


SMOOTH_RELAX_DEFAULT = 1.5


import bpy


import math


import re


import time


import traceback


from mathutils import Matrix, Vector


from . import translations, native_build, mesh_ops, msfs_data, update_check


from .mesh_ops import MESHOPT_LOCK_BORDER, MESHOPT_ERROR_ABSOLUTE, MESHOPT_PRUNE, object_is_skinned, simplify_object


from .native_build import native_available, try_load_native


MODE_ITEMS = [('CAREFUL', 'Careful', 'Most precise: locks open edges, low Target Error, no attribute-crossing'), ('STANDARD', 'Standard', 'Balanced: keeps UVs/normals, Vertex Update on, moderate Target Error'), ('AGGRESSIVE', 'Aggressive', 'Permissive + Prune + protected UV seams, higher Target Error'), ('VERY_AGGRESSIVE', 'Very Aggressive', 'Like Aggressive with very low attribute weights and a higher Target Error. meshopt only - may stop above the requested percentage'), ('VERY_AGGRESSIVE_ALT', 'Very Aggressive Alternative', 'Very Aggressive plus a Decimate pass down to the exact percentage, with UV seams protected. Which of the two works better depends on the model')]


FACTORY_MODE_PRESETS = {'CAREFUL': dict(lock_border=True, use_prune=False, use_permissive=False, protect_uv_seams=False, protect_material_borders=False, repair_uv_islands=False, use_attributes=True, use_vertex_update=False, normal_weight=0.5, uv_weight=0.5, target_error=0.02, preprune_threshold=0.0, use_decimate_finish=False), 'STANDARD': dict(lock_border=False, use_prune=False, use_permissive=False, protect_uv_seams=False, protect_material_borders=False, repair_uv_islands=False, use_attributes=True, use_vertex_update=True, normal_weight=0.5, uv_weight=0.5, target_error=0.15, preprune_threshold=0.0, use_decimate_finish=False), 'AGGRESSIVE': dict(lock_border=False, use_prune=True, use_permissive=True, protect_uv_seams=True, protect_material_borders=False, repair_uv_islands=False, use_attributes=True, use_vertex_update=True, normal_weight=0.2, uv_weight=0.2, target_error=0.3, preprune_threshold=0.02, use_decimate_finish=False), 'VERY_AGGRESSIVE': dict(lock_border=False, use_prune=True, use_permissive=True, protect_uv_seams=False, protect_material_borders=False, repair_uv_islands=True, use_attributes=True, use_vertex_update=True, normal_weight=0.01, uv_weight=1.0, target_error=0.5, preprune_threshold=0.07, use_decimate_finish=False), 'VERY_AGGRESSIVE_ALT': dict(lock_border=False, use_prune=True, use_permissive=True, protect_uv_seams=True, protect_material_borders=False, repair_uv_islands=False, use_attributes=True, use_vertex_update=True, normal_weight=0.01, uv_weight=1.0, target_error=0.5, preprune_threshold=0.07, use_decimate_finish=True)}


MERGE_NARROW_TEXTURE = 1024
PRO_ONLY_SLOT_FIELDS = ('use_previous_lod', 'limit_prune', 'dilate_borders', 'regularize_mode', 'blend_colors_meshopt', 'flip_slivers')
PRO_ONLY_GLOBAL_FIELDS = ('use_vcolor_lock', 'queue_lod_preview')
PRO_ONLY_FIELDS = PRO_ONLY_SLOT_FIELDS + PRO_ONLY_GLOBAL_FIELDS

def pro_only_annotations():
    return {'use_previous_lod': bpy.props.BoolProperty(name='Build from Previous LOD', default=False, description='Available in SimplyFive Pro\n\nSimplify from the previous LOD instead of lod 0 (chained LODs): gentler steps, accumulating error. The percentage still means % of lod 0. Falls back to lod 0 if the previous LOD is missing'), 'limit_prune': bpy.props.BoolProperty(name='Limit Prune', default=False, description='Available in SimplyFive Pro\n\nStop the prunes from deleting whole parts. Pre-prune is capped at a small share of the triangles, and if Prune still drops the result far below the requested percentage, Target Error is lowered and simplification re-run. Turn off when Prune is meant to strip parts on a distant LOD'), 'dilate_borders': bpy.props.BoolProperty(name='Crown & Branches', default=False, description='Available in SimplyFive Pro\n\nEnable manual or automatic expansion of foliage cards and cut branches thinner than the chosen threshold. At zero, branches are kept. Disables Lock Open Edges'), 'regularize_mode': bpy.props.EnumProperty(name='Regularize', description='Available in SimplyFive Pro\n\nmeshopt_SimplifyRegularize: more uniform triangles, at some cost to appearance and triangle count', items=[('OFF', 'Off', 'Available in SimplyFive Pro\n\nNo regularization'), ('LIGHT', 'Regularize Light', 'Available in SimplyFive Pro\n\nmeshopt_SimplifyRegularizeLight: milder uniformity bias'), ('FULL', 'Regularize', 'Available in SimplyFive Pro\n\nmeshopt_SimplifyRegularize: full uniformity bias')], default='OFF'), 'blend_colors_meshopt': bpy.props.FloatProperty(name='Accurate Vertex Colors', default=0.0, min=0.0, max=1.0, precision=3, description="Available in SimplyFive Pro\n\nBlend vertex colors along the collapse instead of keeping the surviving vertex's color. 0 is off. Higher values also let the color steer which edges collapse. Switches Vertex Update and Regularize on"), 'flip_slivers': bpy.props.BoolProperty(name='Fix Sliver Triangles', default=False, description='Available in SimplyFive Pro\n\nRotate the long edge of every needle-thin triangle onto its neighbour when that widens the pair. No vertex moves, creases and seams are not crossed. Scans are full of them')}

PRO_DETAIL_ROWS = ((0, (), (('use_previous_lod', {}),)),
 (0, (), (('target_error', {}),)),
 (0, (), (('preprune_threshold', {'slider': True}),)),
 (0, (), (('lock_border', {}),)),
 (0, (), (('dilate_borders', {}),)),
 (0, (), (('use_prune', {}),)),
 (0, ('use_prune',), (('limit_prune', {}),)),
 (0, (), (('use_permissive', {}),)),
 (0, ('use_permissive', 'use_attributes', '!use_decimate_finish'), (('protect_uv_seams', {}),)),
 (0,
  ('use_permissive', 'use_attributes', 'use_decimate_finish'),
  'Protect UV Seams: on (Decimate finish)'),
 (0, ('use_permissive', 'use_attributes'), (('protect_material_borders', {}),)),
 (0, (('protect_uv_seams', 'use_decimate_finish'),), (('use_decimate_finish', {}),)),
 (0, (), (('use_attributes', {}),)),
 (0, ('use_attributes',), (('normal_weight', {}), ('uv_weight', {}))),
 (0, (), (('flip_slivers', {}),)),
 (0, ('use_attributes',), (('use_vertex_update', {}),)),
 (0, (), (('regularize_mode', {'expand': True}),)),
 (0, ('use_attributes',), (('blend_colors_meshopt', {'slider': True}),)))
PRO_DETAIL_FROM_LOD2 = {"use_previous_lod"}

def _pro_row_visible(slot, requires):
    """Pro's own show/hide conditions, read off the slot. The twelve real engine
    fields are what drive these, so the mirror follows the selected Mode.

    Conditions are ANDed, a leading '!' negates one, and a nested tuple is an
    OR - Pro has rows that appear when either of two switches is on."""
    for name in requires:
        if isinstance(name, (tuple, list)):
            if not any(_pro_row_visible(slot, (alt,)) for alt in name):
                return False
            continue
        want = not name.startswith('!')
        if bool(getattr(slot, name.lstrip('!'))) != want:
            return False
    return True

def _draw_pro_details(layout, slot, lod_index):
    """Read-only Pro controls, with Pro's spacing and full-width rows."""
    box = layout.column(align=True)
    box.enabled = False
    first = True
    for _, requires, fields in PRO_DETAIL_ROWS:
        if not _pro_row_visible(slot, requires):
            continue
        if not isinstance(fields, str):
            fields = tuple((name, kw) for name, kw in fields
                           if lod_index >= 2 or name not in PRO_DETAIL_FROM_LOD2)
            if not fields:
                continue
        if not first:
            box.separator(factor=0.6)
        first = False
        row = box.row(align=True)
        if isinstance(fields, str):
            row.label(text=fields, icon='INFO', text_ctxt=translations.CONTEXT)
        else:
            for name, kwargs in fields:
                row.prop(slot, name, **kwargs)
    if PRO_URL:
        layout.operator("wm.url_open", text="Get SimplyFive Pro",
                        icon='UNLOCKED', text_ctxt=translations.CONTEXT).url = PRO_URL

def make_lod_slot_class(class_name, default_percent, default_mode, default_distance, normals_default='PRESERVE', on_target=None):
    """Create a slot with its own default mode, percentage and distance."""
    preset = FACTORY_MODE_PRESETS[default_mode]
    target_update = {} if on_target is None else {'update': on_target}
    annotations = {'percent': bpy.props.FloatProperty(name='%', default=default_percent, min=0.1, max=100.0, description='Percentage of the original triangle count to keep for this LOD', **target_update), 'target_mode': bpy.props.EnumProperty(name='Target', description="Which unit this level's size is asked for in", items=[('PERCENT', '%', 'Keep a percentage of the source triangle count', 'NONE', 0), ('TRIANGLES', 'Tris', 'Reduce to an absolute triangle count. Platform budgets are written this way, and unlike a percentage it does not compound along a chained LOD', 'MESH_DATA', 1), ('DISTANCE', 'm', 'Viewing distance in metres: the error stays within one pixel there. Screen height and camera FOV are in Preferences', 'NONE', 2)], default='PERCENT'), 'target_distance': bpy.props.FloatProperty(name='Distance', default=default_distance, min=0.1, soft_max=1000.0, precision=1, description='Viewing distance in metres this LOD is built for'), 'distance_max_tris': bpy.props.IntProperty(name='Max Triangles', default=0, min=0, soft_max=1000000, description='Cap for the distance target: a level that keeps more is cut down to this count, past one pixel. 0 = no cap'), 'target_tris': bpy.props.IntProperty(name='Triangles', default=max(1, int(default_percent * 200)), min=1, soft_max=1000000, description='Triangle count to reduce this LOD to. Counted on the finished object, after welding and any Decimate finish', **target_update), 'result_status': bpy.props.StringProperty(name='Result Status', default='', options={'HIDDEN'}), 'result_for': bpy.props.StringProperty(name='Result For', default='', options={'HIDDEN'}), 'result_requested': bpy.props.IntProperty(name='Requested', default=0, options={'HIDDEN'}), 'result_tris': bpy.props.IntProperty(name='Result', default=0, options={'HIDDEN'}), 'result_reason': bpy.props.StringProperty(name='Result Reason', default='', options={'HIDDEN'}), 'result_warnings': bpy.props.StringProperty(name='Result Warnings', default='', description='One per line: what this level lost or refused to carry, filled in by the last generation'), 'result_level': bpy.props.StringProperty(name='Result Level', default='', description='ERROR for a missed count, INFO for a level that hit it but spent it on geometry that could not collapse'), 'result_note': bpy.props.StringProperty(name='Result Note', default='', description='Which parts came out untouched, filled in by the last generation'), 'result_hint': bpy.props.StringProperty(name='Result Hint', default='', options={'HIDDEN'}), 'simplify_mode': bpy.props.EnumProperty(name='Mode', description='Applies a set of options to this LOD. Changing any of them by hand switches this to Custom', items=mode_items, default=next((i for i, item in enumerate(MODE_ITEMS) if item[0] == default_mode)), update=_on_mode_change), 'target_error': bpy.props.FloatProperty(name='Target Error', default=preset['target_error'], min=0.0, max=TARGET_ERROR_MAX, precision=4, description='Available in SimplyFive Pro\n\nMax deviation, relative to mesh extents. Simplification stops early if it would exceed this before reaching the target percentage'), 'lock_border': bpy.props.BoolProperty(name='Lock Open Edges', default=preset['lock_border'], description='Available in SimplyFive Pro\n\nPrevent open/boundary edges from moving during simplification'), 'use_prune': bpy.props.BoolProperty(name='Prune (aggressive)', default=preset['use_prune'], description='Available in SimplyFive Pro\n\nmeshopt_SimplifyPrune: lets the simplifier discard cheap disconnected components instead of only collapsing edges. Helps when the LOD stops well above its target'), 'protect_uv_seams': bpy.props.BoolProperty(name='Protect UV Seams', default=preset['protect_uv_seams'], description='Available in SimplyFive Pro\n\nmeshopt_SimplifyVertex_Protect: locks vertices whose UV differs across a shared position, so Permissive collapses everywhere except UV seams. Only used together with Permissive'), 'protect_material_borders': bpy.props.BoolProperty(name='Protect Material Borders', default=preset['protect_material_borders'], description='Available in SimplyFive Pro\n\nSame meshopt_SimplifyVertex_Protect flag, on vertices whose material differs across a shared position. Far fewer vertices than UV seams, so it costs much less. Only used together with Permissive - without it material borders are already kept'), 'repair_uv_islands': bpy.props.BoolProperty(name='Repair Torn UV Islands', default=preset['repair_uv_islands'], description="A collapse across an unprotected UV seam leaves a triangle with corners from two islands, and its texture smears across the atlas. Such a corner gets the UV of its triangle's island, read off the source. The triangle count does not change"), 'use_permissive': bpy.props.BoolProperty(name='Permissive (aggressive)', default=preset['use_permissive'], description='Available in SimplyFive Pro\n\nmeshopt_SimplifyPermissive: allows collapsing across UV/normal seams while the error stays acceptable. Lower triangle count for some UV distortion'), 'use_attributes': bpy.props.BoolProperty(name='Preserve UVs & Normals', default=preset['use_attributes'], description='Available in SimplyFive Pro\n\nmeshopt_simplifyWithAttributes: UV seams and hard edges enter the error metric as attribute discontinuities instead of being locked'), 'use_vertex_update': bpy.props.BoolProperty(name='Vertex Update (moves UVs, more aggressive)', default=preset['use_vertex_update'], description='Available in SimplyFive Pro\n\nmeshopt_simplifyWithUpdate: moves vertex positions and UVs to fit the new topology instead of only picking among original vertices. Less distortion at aggressive ratios, at the cost of some UV drift'), 'normal_weight': bpy.props.FloatProperty(name='Normal Weight', default=preset['normal_weight'], min=0.0, soft_max=1.0, max=2.0, description='Available in SimplyFive Pro\n\nWeight of surface normals in the error metric. 0 = shading may distort freely. meshoptimizer suggests around 1.0'), 'uv_weight': bpy.props.FloatProperty(name='UV Weight', default=preset['uv_weight'], min=0.0, soft_max=1.0, max=100.0, description='Available in SimplyFive Pro\n\nWeight of UV coordinates in the error metric. 0 = texture may stretch freely. UVs are 0-1 while positions are in scene units, so large meshes need values above 1 (meshoptimizer suggests 10-100)'), 'normals_mode': bpy.props.EnumProperty(name='Normals', description='Normals of the finished LOD. Source normals stop matching the geometry at low polycounts', items=NORMAL_ITEMS, default='PRESERVE'), 'smooth_angle': bpy.props.FloatProperty(name='Smooth Angle', default=SMOOTH_ANGLE_DEFAULT, min=0.0, max=math.pi, subtype='ANGLE', description='An edge above this angle is marked sharp on its own'), 'flatten_panels': bpy.props.BoolProperty(name='Flatten Panels', default=False, description='Take the normals of flat panels from their own plane. Fixes flat geometry that shades as curved after the chamfer around it collapsed'), 'panel_bevel_ratio': bpy.props.FloatProperty(name='Bevel Ratio', default=0.02, min=0.0, max=1.0, precision=4, step=0.1, description="Largest border face, as a share of the panel's area, still counted as a chamfer. Higher catches wider chamfers, lower protects rounded shapes. 0 = off"), 'merge_narrow': bpy.props.BoolProperty(name='Merge Narrow Islands', default=True, description='An island narrower than 4 texels at Texture Size joins its neighbour, and the hard edges between them are dropped. Fewer islands, fewer hard edges on thin strips'), 'texture_size': bpy.props.EnumProperty(name='Texture Size', default='1024', items=[('256', '256', ''), ('512', '512', ''), ('1024', '1024', ''), ('2048', '2048', ''), ('4096', '4096', '')], description='Texture resolution this level is meant for'), 'smooth_normal_relax': bpy.props.FloatProperty(name='Smoothing', default=SMOOTH_RELAX_DEFAULT, min=0.0, max=5.0, precision=2, description='How hard the normals are relaxed afterwards, never across a hard edge. 0 = plain normals, 5 = very soft. Costs one pass per unit'), 'use_decimate_finish': bpy.props.BoolProperty(name='Finish with Decimate', default=False, description="Available in SimplyFive Pro\n\nReach the target percentage with Blender's Decimate (Collapse) when meshoptimizer stops short. Distorts UVs less than Permissive/Sloppy. Turns on Protect UV Seams and uses the importance mask"), 'preprune_threshold': bpy.props.FloatProperty(name='Pre-prune', default=preset.get('preprune_threshold', 0.0), min=0.0, max=0.2, precision=3, description='Available in SimplyFive Pro\n\nmeshopt_simplifyPrune as a pre-pass: drops disconnected components smaller than this fraction of the mesh, before the main simplification. 0 = off. Independent of Target Error, unlike the Prune checkbox'), 'show_details': bpy.props.BoolProperty(name='Details', default=False, description='Available in SimplyFive Pro\n\nPer-LOD parameters: error, option flags, attribute weights, importance mask'), 'show_result': bpy.props.BoolProperty(name='Result', default=True, description='Show why this level came out the way it did. Collapsed, the count line stays')}
    annotations.update(pro_only_annotations())
    return type(class_name, (bpy.types.PropertyGroup,), {'__annotations__': annotations, 'lodgen_default_mode': default_mode})


_applying_preset = False


TOGETHER_BLOCKERS = ('use_decimate_finish',)


_generating = False


_generate_busy = False


_GEN_JOB = {'progress': 0.0, 'kind': ''}


_dismissed_notes = set()


_DEFERRED_CALLS = set()


def get_mode_preset(mode):
    return FACTORY_MODE_PRESETS.get(mode)


def _on_mode_change(self, context):
    global _applying_preset
    if _applying_preset:
        return
    preset = get_mode_preset(self.simplify_mode)
    if preset is None:
        return
    _applying_preset = True
    try:
        for key, value in preset.items():
            setattr(self, key, value)
    finally:
        _applying_preset = False


def mode_items(self, context):
    # Explicit values preserve the enum numbers saved by Light 1.4.4.
    together = bool(context and context.scene.lodgen_light_props.simplify_together)
    current = self.get('simplify_mode', next(i for i,x in enumerate(MODE_ITEMS)
                                           if x[0] == self.lodgen_default_mode))
    return [(ident, label, tip, 'NONE', i) for i,(ident,label,tip) in enumerate(MODE_ITEMS)
            if not together or ident != 'VERY_AGGRESSIVE_ALT' or i == current]


def stored_mode_number(slot):
    return next(i for i,x in enumerate(MODE_ITEMS) if x[0] == slot.simplify_mode)


def lod_subject(obj):
    return obj


def mesh_job_busy():
    return _generate_busy or _generating


def _level_options(slot, props):
    options = MESHOPT_LOCK_BORDER if slot.lock_border else 0
    if props.use_error_absolute:
        options |= MESHOPT_ERROR_ABSOLUTE
    if slot.use_prune:
        options |= MESHOPT_PRUNE
    if slot.use_permissive:
        options |= native_build.MESHOPT_PERMISSIVE
    return options


def _level_settings(slot, props, i):
    return dict(use_vertex_update=slot.use_vertex_update,
        protect_uv_seams=slot.protect_uv_seams or _decimate_finish_on(slot),
        protect_material_borders=slot.protect_material_borders,
        use_vcolor_importance=props.use_vcolor_importance,
        importance_weight=props.vcolor_importance_weight,
        importance_strength=props.vcolor_importance_weight,
        importance_source=props.importance_source, importance_vgroup=props.importance_vgroup,
        drop_duplicates=drop_duplicates_enabled(),
        fill_tiny_holes=props.fill_holes, fill_holes_span=props.fill_holes_size/100.0,
        fill_new_holes=fill_new_holes_enabled(), skip_unwrapped_uv=skip_unwrapped_uv_enabled(),
        gpu_optimize=props.gpu_optimize, preprune_budget=1.0, retarget_steps=0,
        preprune_threshold=slot.preprune_threshold, use_multi_uv=props.use_multi_uv,
        normals_mode=slot.normals_mode, smooth_angle=slot.smooth_angle,
        flatten_panels=slot.flatten_panels, panel_bevel_ratio=slot.panel_bevel_ratio,
        texture_size=MERGE_NARROW_TEXTURE,
        smooth_normal_relax=slot.smooth_normal_relax,
        use_decimate_finish=_decimate_finish_on(slot), check_shape=check_silhouette_enabled(),
        repair_uv_islands=(slot.simplify_mode == 'VERY_AGGRESSIVE' and slot.use_permissive
                          and slot.use_attributes and not slot.protect_uv_seams
                          and not _decimate_finish_on(slot)), level=i)


def _lock_hint(slot):
    return 'Try a more aggressive Mode.'


def _unlock_hint(slot, raise_error=False):
    return 'Try a more aggressive Mode.'


def _prune_keep_hint(slot, low):
    return 'Use a Mode without Pre-prune (Careful or Standard).'


def _keep_parts_hint(slot):
    return 'Try Careful to keep small parts.'


def _draw_mode_menu(menu,context):
    slot=getattr(context.scene.lodgen_light_props,f'lod_{menu.lod_index}')
    for ident,label,tip,*_ in mode_items(slot,context):
        row=menu.layout.row()
        row.enabled=not(context.scene.lodgen_light_props.simplify_together and ident=='VERY_AGGRESSIVE_ALT')
        op=row.operator('lodgenlight.set_mode',text=label,
                        icon='RADIOBUT_ON' if slot.simplify_mode==ident else 'RADIOBUT_OFF', text_ctxt=translations.CONTEXT)
        op.mode,op.lod_index=ident,menu.lod_index
    menu.layout.separator()
    for ident,label,tip in MODE_PRO_ONLY:
        row=menu.layout.row();row.enabled=False
        row.operator('lodgenlight.pro_only',text=label,icon='LOCKED', text_ctxt=translations.CONTEXT).tip=tip


def _draw_normals_menu(menu,context):
    slot=getattr(context.scene.lodgen_light_props,f'lod_{menu.lod_index}')
    for ident,label,tip,*_ in NORMAL_ITEMS:
        op=menu.layout.operator('lodgenlight.set_normals',text=label,
            icon='RADIOBUT_ON' if slot.normals_mode==ident else 'RADIOBUT_OFF', text_ctxt=translations.CONTEXT)
        op.mode,op.lod_index=ident,menu.lod_index
    menu.layout.separator()
    row=menu.layout.row();row.enabled=False
    row.operator('lodgenlight.pro_only',text='Preserve + Vegetation Cage',icon='LOCKED', text_ctxt=translations.CONTEXT).tip='Preserve, then the foliage takes its normals from the crown cage (Vegetation tab). The trunk keeps its own'


def _make_menus(prefix,label,draw):
    return [type(f'{prefix}_{i}',(bpy.types.Menu,),
                 {'bl_idname':f'{prefix}_{i}','bl_label':label,'lod_index':i,'draw':draw})
            for i in range(1,MAX_LODS+1)]


def draw_normals_props(layout,slot,props,with_slivers=False):
    idx=next(i for i in range(1,MAX_LODS+1) if getattr(props,f'lod_{i}')==slot)
    row=layout.split(factor=0.25,align=True)
    row.label(text='Normals:', text_ctxt=translations.CONTEXT)
    row.menu(f'LODGENLIGHT_MT_normals_{idx}',text=next(x[1] for x in NORMAL_ITEMS if x[0]==slot.normals_mode), text_ctxt=translations.CONTEXT)
    if slot.normals_mode=='RECALC_LOOPS' and not merge_settings()[0]:
        layout.label(text='Turn on Merge by Distance in Preferences',icon='ERROR', text_ctxt=translations.CONTEXT)
    if slot.normals_mode in {'RECALC_SMOOTH','RECALC_LOOPS'}:
        row=layout.row(align=True)
        if slot.normals_mode=='RECALC_SMOOTH':
            row.prop(slot,'smooth_angle',text='Crease',text_ctxt=translations.CONTEXT)
        else:row.prop(slot,'smooth_angle')
        row.prop(slot,'smooth_normal_relax',text='Smoothing',text_ctxt=translations.CONTEXT)
    if slot.normals_mode=='RECALC_LOOPS':
        layout.prop(slot,'flatten_panels')
        if slot.flatten_panels:layout.prop(slot,'panel_bevel_ratio')


def _draw_skin_warning(layout,obj):
    if object_is_skinned(obj):
        layout.label(text='Weight transfer is in SimplyFive Pro.',icon='INFO', text_ctxt=translations.CONTEXT)
    if obj.data.shape_keys and len(obj.data.shape_keys.key_blocks)>1:
        layout.label(text='Shape key transfer is in SimplyFive Pro.',icon='INFO', text_ctxt=translations.CONTEXT)


def register():
    for cls in classes:
        translations.prepare_class(cls)
        bpy.utils.register_class(cls)
    bpy.types.Scene.lodgen_light_props=bpy.props.PointerProperty(type=LightProps)
    # A separate RNA registration lets Pro and Light be disabled independently.
    # Both editions read the same stored ID-property key.
    bpy.types.Material.lodgen_light_remove_from=bpy.props.EnumProperty(
        name='Remove From',items=REMOVE_FROM_ITEMS,default='KEEP',
        get=_material_remove_get,set=_material_remove_set,translation_context=translations.CONTEXT)
    bpy.app.translations.register(__name__,translations._build_translations_dict())
    bpy.types.UI_MT_button_context_menu.append(_draw_level_context_menu)
    for fn in (_drop_stale_scans,):
        if fn not in bpy.app.handlers.depsgraph_update_post:bpy.app.handlers.depsgraph_update_post.append(fn)
    for handlers in (bpy.app.handlers.load_post,bpy.app.handlers.undo_post,bpy.app.handlers.redo_post):
        if _drop_all_scans not in handlers:handlers.append(_drop_all_scans)
    for fn in (_drop_session_globals,_migrate_light,_lod_switch_after_load):
        if fn not in bpy.app.handlers.load_post:bpy.app.handlers.load_post.append(fn)
    for fn,delay in ((_migrate_light,0.0),(_lod_switch_after_load,0.5),(_deferred_update_check,5.0)):
        if not bpy.app.timers.is_registered(fn):bpy.app.timers.register(fn,first_interval=delay,persistent=True)
    try_load_native()
    if _STATS_DRAW[0] is None and not bpy.app.background:
        _STATS_DRAW[0]=bpy.types.SpaceView3D.draw_handler_add(_draw_panel_stats,(), 'WINDOW','POST_PIXEL')


def _material_remove_get(self):
    if self.bl_rna.properties.get('lodgen_remove_from') is not None and self.is_property_set('lodgen_remove_from'):
        value=getattr(self,'lodgen_remove_from')
        raw=0 if value=='KEEP' else int(value)
        self['lodgen_remove_from']=raw
        return raw
    return int(self.get('lodgen_remove_from',0))


def _material_remove_set(self,value):
    self['lodgen_remove_from']=int(value)
    if self.bl_rna.properties.get('lodgen_remove_from') is not None:
        self.lodgen_remove_from='KEEP' if value==0 else str(value)


def unregister():
    if _STATS_DRAW[0] is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_STATS_DRAW[0],'WINDOW')
        _STATS_DRAW[0]=None
    try:
        update_check.cancel()
        _cancel_deferred_calls()
        for fn in (_migrate_light,_lod_switch_tick,_lod_switch_after_load,_deferred_update_check):
            if bpy.app.timers.is_registered(fn):bpy.app.timers.unregister(fn)
        for handlers in (bpy.app.handlers.load_post,bpy.app.handlers.undo_post,bpy.app.handlers.redo_post,bpy.app.handlers.depsgraph_update_post):
            for fn in (_drop_stale_scans,_drop_all_scans,_drop_session_globals,_migrate_light,_lod_switch_after_load):
                if fn in handlers:handlers.remove(fn)
        bpy.types.UI_MT_button_context_menu.remove(_draw_level_context_menu)
        _drop_all_scans()
        bpy.app.translations.unregister(__name__)
        del bpy.types.Material.lodgen_light_remove_from
        del bpy.types.Scene.lodgen_light_props
        for cls in reversed(classes):bpy.utils.unregister_class(cls)
    finally:
        native_build.unload_native()


NORMAL_ITEMS = [('PRESERVE', 'Preserve (from source)', "Carry the source mesh's normals onto the LOD. Best while simplification is moderate", 0), ('RECALC_SMOOTH', 'Recalculate + Smooth (experimental)', 'meshoptimizer generates the normals and then relaxes them, keeping edges above the angle hard. Evens out the blotchy shading an irregular triangulation leaves. Writes custom split normals, so it replaces edge marking instead of adding to it', 1), ('RECALC_LOOPS', 'Recalculate + Sharp Loops', 'Like Auto Smooth, but closes broken feature loops: a second, lower angle continues a line that has already started, short gaps are bridged, and stray fragments are dropped. For decimated meshes where a single threshold leaves loops open', 3)]


def _draw_queue_mirror(layout, props):
    """Pro's batch queue panel, greyed. Header, scales, icons and order are
    Pro's: the point is to show the panel, not to describe it.

    The dead part is an inner column, never the box itself. enabled applies to
    a layout and everything under it at draw time, whatever order it was set
    in, so disabling the box takes the header's arrow with it: the section
    opens once - that draw still had it live - and then cannot be closed
    again. _draw_pro_details warns about the same trap for its Get Pro
    button; this is the same mistake one level up."""
    box = layout.box()
    header = box.row(align=True)
    header.prop(props, "show_queue",
                icon='TRIA_DOWN' if props.show_queue else 'TRIA_RIGHT',
                emboss=False)
    if not props.show_queue:
        return
    # Real widgets, drawn dead: enabled=False greys them and swallows the
    # clicks, where layout.active would only dim them and leave them editable.
    dead = box.column()
    dead.enabled = False
    dead.label(text="Batch queue - available in Pro", icon='INFO', text_ctxt=translations.CONTEXT)
    add = dead.row(align=True)
    add.scale_y = 1.5
    add.operator("lodgenlight.pro_only", text="Add Selected to Queue",
                 icon='ADD', text_ctxt=translations.CONTEXT).tip = "Queue every selected mesh with the "\
        "settings on screen"
    row = dead.row()
    row.template_list("LODGENLIGHT_UL_tasks", "", props, "tasks",
                      props, "task_index", rows=4)
    side = row.column(align=True)
    side.operator("lodgenlight.pro_only", text="",
                  icon='REMOVE', text_ctxt=translations.CONTEXT).tip = "Remove the selected task"
    side.separator()
    side.operator("lodgenlight.pro_only", text="",
                  icon='TRIA_UP', text_ctxt=translations.CONTEXT).tip = "Move the selected task"
    side.operator("lodgenlight.pro_only", text="",
                  icon='TRIA_DOWN', text_ctxt=translations.CONTEXT).tip = "Move the selected task"
    dead.operator("lodgenlight.pro_only", text="Apply Settings to Selected",
                  icon='PASTEDOWN', text_ctxt=translations.CONTEXT).tip = ("Write the settings on screen into "
                                           "the task of every selected mesh")
    preview = dead.row(align=True)
    preview.prop(props, "queue_lod_preview", slider=True)
    preview.operator("lodgenlight.pro_only", text="",
                     icon='HIDE_OFF', text_ctxt=translations.CONTEXT).tip = "Unhide every LOD in the queue"
    run = dead.row(align=True)
    run.scale_y = 1.8
    run.operator("lodgenlight.pro_only", text="Generate All Tasks",
                 icon='PLAY', text_ctxt=translations.CONTEXT).tip = "Generate every enabled task in order"
    dead.operator("lodgenlight.pro_only", text="Clear Queue",
                  icon='TRASH', text_ctxt=translations.CONTEXT).tip = "Remove every task from the queue"
    # On the box, not in `dead`: this one is meant to be clicked. Same button
    # the Details mirror ends with, for the same reason.
    if PRO_URL:
        box.operator("wm.url_open", text="Get SimplyFive Pro",
                     icon='UNLOCKED', text_ctxt=translations.CONTEXT).url = PRO_URL


MODE_PRO_ONLY = (
    ('CLEAR_SIMPLIFY', "Clear Simplify",
     "Geometry only - no UVs, materials or colors carried - at a high Target "
     "Error, with normals rebuilt from the result. For very far/simple LODs"),
    ('SCAN', "Scan",
     # Pro's wording verbatim: the row is a quotation, not a description.
     "Photogrammetry: shape, UV layout and vertex colors come first, at the "
     "cost of normal accuracy. Also an aggressive pre-prune pass that clears "
     "scanning debris"),
)


PRO_URL = "https://zloy-pingvin.github.io/SimplyFive-Light/#pricing"


@bpy.app.handlers.persistent
def _lod_switch_after_load(*args):
    scene = bpy.context.scene
    props = getattr(scene, "lodgen_light_props", None) if scene is not None else None
    if props is not None and props.lod_auto_switch:
        lod_switch_start()


class LODGENLIGHT_OT_view_lod_distance(bpy.types.Operator):
    bl_idname = 'lodgenlight.view_lod_distance'
    bl_label = 'View from LOD Distance'
    bl_description = 'Look at this level from its distance, through a lens matching the Camera FOV in Preferences'
    lod_index: bpy.props.IntProperty(default=1, min=1, max=MAX_LODS, options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return context.space_data is not None and context.space_data.type == 'VIEW_3D' and (context.active_object is not None)

    def execute(self, context):
        props = context.scene.lodgen_light_props
        slot = getattr(props, f'lod_{self.lod_index}')
        obj = lod_subject(context.active_object)
        m = match_lod_name(obj.name)
        family = find_lod_family(m.group(1) if m else obj.name)
        target = family.get(self.lod_index) or family.get(0) or obj
        lo = hi = None
        for corner in target.bound_box:
            p = target.matrix_world @ Vector(corner)
            lo = p.copy() if lo is None else Vector(map(min, lo, p))
            hi = p.copy() if hi is None else Vector(map(max, hi, p))
        space = context.space_data
        r3 = space.region_3d
        r3.view_perspective = 'PERSP'
        r3.view_location = (lo + hi) * 0.5
        unit = context.scene.unit_settings.scale_length or 1.0
        r3.view_distance = slot.target_distance / unit
        prefs = _addon_prefs()
        fov = getattr(prefs, 'camera_fov', math.radians(60.0))
        r3.update()
        got = r3.window_matrix[1][1]
        if got > 0.0:
            space.lens = space.lens * (1.0 / math.tan(fov / 2.0)) / got
            r3.update()
        if space.clip_end < r3.view_distance * 2.0:
            space.clip_end = r3.view_distance * 2.0
        self.report({'INFO'}, ui_text.render(ui_text.message('{0} from {1}', target.name, length_text(context, slot.target_distance))))
        return {'FINISHED'}


class LODGENLIGHT_OT_check_updates(bpy.types.Operator):
    bl_idname = 'lodgenlight.check_updates'
    bl_label = 'Check Now'
    bl_description = 'Ask the product site whether a newer version exists'

    def execute(self, context):
        if not run_update_check(force=True):
            self.report({'INFO'}, ui_text.render('A check is already running.'))
        return {'FINISHED'}


@bpy.app.handlers.persistent
def _drop_stale_scans(scene, depsgraph):
    """is_updated_geometry fires for a mesh edited any way tested - operators,
    bmesh, raw foreach_set - and not for an untouched source when the LOD
    objects are created next to it."""
    if not _SOURCE_SCANS:
        return
    for upd in depsgraph.updates:
        if not upd.is_updated_geometry:
            continue
        name = getattr(upd.id, "name", None)
        _SOURCE_SCANS.pop(name, None)
        for key, scan in list(_SOURCE_SCANS.items()):
            if scan.get("mesh") == name:
                del _SOURCE_SCANS[key]


@bpy.app.handlers.persistent
def _drop_all_scans(*args):
    _SOURCE_SCANS.clear()
    _SOURCE_CHECK_RESULTS.clear()


class LODGENLIGHT_OT_generate(bpy.types.Operator):
    bl_idname = 'lodgenlight.generate'
    bl_label = 'Generate LODs'
    bl_description = 'Create every configured LOD, from lod_0'
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return native_available() and (not mesh_job_busy()) and (context.active_object is not None) and (context.active_object.type == 'MESH')

    def invoke(self, context, event):
        """From the panel: one step a timer tick (the scans, then a level),
        the panel greyed and the button a progress bar between them (his
        call, as Bake). Esc stops before the next level. A script calls
        execute() straight, as before."""
        global _generate_busy
        if _generate_busy:
            return {'CANCELLED'}
        if bpy.app.background:
            return self.execute(context)
        _generate_busy = True
        _GEN_JOB.update(progress=0.0, kind='LOD')
        self._stop_asked = False
        self._gen = self._steps(bpy.context)
        _redraw_ui(context)
        wm = context.window_manager
        self._timer = wm.event_timer_add(0.05, window=context.window)
        wm.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type == 'ESC' and event.value == 'PRESS':
            self._stop_asked = True
            return {'RUNNING_MODAL'}
        if event.type != 'TIMER':
            return {'PASS_THROUGH'} if event.type in GEN_NAV_EVENTS else {'RUNNING_MODAL'}
        try:
            _GEN_JOB['progress'] = next(self._gen)
        except StopIteration as stop:
            self._end_busy(context)
            return stop.value
        except BaseException:
            self._end_busy(context)
            raise
        _redraw_ui(context)
        return {'RUNNING_MODAL'}

    def cancel(self, context):
        gen = getattr(self, '_gen', None)
        if gen is not None:
            gen.close()
        self._end_busy(context)

    def _end_busy(self, context):
        global _generate_busy
        _generate_busy = False
        _GEN_JOB.update(progress=0.0, kind='')
        timer = getattr(self, '_timer', None)
        if timer is not None:
            context.window_manager.event_timer_remove(timer)
            self._timer = None
        _redraw_ui(context)

    def execute(self, context):
        self._stop_asked = False
        return _drain(self._steps(context))

    def _steps(self, context):
        global _generating
        _generating = True
        self._editing = None
        try:
            with mesh_ops.source_cache():
                return (yield from self._run(context))
        except Exception:
            return stopped_midway(self, context)
        finally:
            _generating = False

    def _run(self, context):
        yield 0.0
        if self._stop_asked:
            self.report({'WARNING'}, ui_text.render('Stopped before the first LOD.'))
            return {'CANCELLED'}
        _lineup_restore(context)
        editing = suspend_edit_mode(context)
        self._editing = editing
        props = context.scene.lodgen_light_props
        parts = together_parts(context, props)
        if parts is not None:
            return (yield from run_together_iter(self, context, props, parts, range(1, props.lod_count + 1), editing))
        _begin_run()
        base, lod0 = resolve_lod0(lod_subject(context.active_object))
        _publish_rename_note(props, [base])
        editing = follow_rename(editing, lod0)
        self._editing = editing
        optimize_lod0(props, lod0)
        scan = source_scan(props, base, lod0)
        coincident = scan['coincident_note']
        unwrapped = scan['unwrapped_note']
        created = []
        levels = list(range(1, props.lod_count + 1))
        steps = len(levels) + 1
        failed, stopped = ([], [])
        remesh_i = 0
        for k, i in enumerate(levels):
            if getattr(self, '_stop_asked', False):
                stopped = levels[k:]
                break
            slot = getattr(props, f'lod_{i}')
            obj, before, after, err = generate_one_lod(context, lod0, base, i, slot, props, scan)
            if obj is not None:
                created.append((obj, before, after, err))
            else:
                failed.append(i)
            yield ((k + 2) / steps)
        if not created:
            resume_edit_mode(context, editing)
            if stopped:
                self.report({'WARNING'}, ui_text.render('Stopped before the first LOD.'))
            else:
                self.report({'ERROR'}, ui_text.render('No LODs were generated.'))
            return {'CANCELLED'}
        copy_switch_distances(props, base, [i for i in levels if i not in failed and i not in stopped])
        missing, _moved = mirror_lod_hierarchy(context)
        props.hierarchy_note = _hierarchy_note(missing)
        props.hierarchy_note_for = base
        for o, _, _, _ in created:
            o.select_set(True)
        context.view_layer.objects.active = created[0][0]
        check_lod_order(props, [base])
        summary = ui_text.join(', ', (ui_text.message('{0} ({1}->{2} tris, err {3:.4f})', o.name, b, a, e) for o, b, a, e in created))
        if stopped:
            self.report({'WARNING'}, ui_text.render(ui_text.message('Stopped: LOD {0} not regenerated. Generated {1}: {2}', ', '.join((str(i) for i in stopped)), len(created), summary)))
        elif failed:
            self.report({'WARNING'}, ui_text.render(ui_text.message('LOD {0} not generated - see System Console. Generated {1}: {2}', ', '.join((str(i) for i in failed)), len(created), summary)))
        elif unwrapped:
            self.report({'WARNING'}, ui_text.render(ui_text.message('{0}: UV map {1} is not unwrapped {2}. Generated {3}: {4}', lod0.name, unwrapped, ui_text.render('and was ignored' if skip_unwrapped_uv_enabled() else 'and blocks simplification'), len(created), summary)))
        elif coincident:
            self.report({'WARNING'}, ui_text.render(ui_text.message('{0}: {1} - those faces cannot simplify. See System Console. Generated {2}: {3}', lod0.name, coincident, len(created), summary)))
        else:
            self.report({'INFO'}, ui_text.render(ui_text.message('Generated {0} LOD(s): {1}', len(created), summary)))
        resume_edit_mode(context, editing)
        return {'FINISHED'}


class LODGENLIGHT_MT_level_actions(bpy.types.Menu):
    bl_label = "LOD"

    def draw(self, context):
        _draw_level_actions(self.layout, context)


class LODGENLIGHT_OT_generate_single(bpy.types.Operator):
    bl_idname = 'lodgenlight.generate_single'
    bl_label = 'Generate This LOD'
    bl_description = 'Regenerate just this LOD from lod_0, replacing it (others untouched)'
    bl_options = {'UNDO'}
    lod_index: bpy.props.IntProperty(default=1, min=1, max=MAX_LODS, options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return native_available() and (not mesh_job_busy()) and (context.active_object is not None) and (context.active_object.type == 'MESH')

    def execute(self, context):
        global _generating
        _generating = True
        self._editing = None
        try:
            return self._run(context)
        except Exception:
            return stopped_midway(self, context)
        finally:
            _generating = False

    def _run(self, context):
        _lineup_restore(context)
        editing = suspend_edit_mode(context)
        self._editing = editing
        props = context.scene.lodgen_light_props
        parts = together_parts(context, props)
        if parts is not None:
            return run_together(self, context, props, parts, [self.lod_index], editing)
        _begin_run([self.lod_index])
        base, lod0 = resolve_lod0(lod_subject(context.active_object))
        _publish_rename_note(props, [base])
        editing = follow_rename(editing, lod0)
        self._editing = editing
        slot = getattr(props, f'lod_{self.lod_index}')
        optimize_lod0(props, lod0)
        scan = source_scan(props, base, lod0)
        coincident = scan['coincident_note']
        unwrapped = scan['unwrapped_note']
        obj, before, after, err = generate_one_lod(context, lod0, base, self.lod_index, slot, props, scan)
        if obj is None:
            resume_edit_mode(context, editing)
            self.report({'ERROR'}, ui_text.render(ui_text.message('LOD {0} failed - see System Console.', self.lod_index)))
            return {'CANCELLED'}
        copy_switch_distances(props, base, [self.lod_index])
        missing, _moved = mirror_lod_hierarchy(context)
        props.hierarchy_note = _hierarchy_note(missing)
        props.hierarchy_note_for = base
        obj.select_set(True)
        context.view_layer.objects.active = obj
        check_lod_order(props, [base])
        msg = ui_text.message('{0}: {1} -> {2} tris, error {3:.4f}', obj.name, before, after, err)
        if unwrapped:
            self.report({'WARNING'}, ui_text.render(ui_text.message('{0}. UV map {1} is not unwrapped {2}.', msg, unwrapped, ui_text.render('and was ignored' if skip_unwrapped_uv_enabled() else 'and blocks simplification'))))
        elif coincident:
            self.report({'WARNING'}, ui_text.render(ui_text.message('{0}. {1}: {2} - those faces cannot simplify.', msg, lod0.name, coincident)))
        else:
            self.report({'INFO'}, ui_text.render(msg))
        resume_edit_mode(context, editing)
        return {'FINISHED'}


class LODGENLIGHT_OT_optimize_lod0(bpy.types.Operator):
    bl_idname = 'lodgenlight.optimize_lod0'
    bl_label = 'Optimize'
    bl_description = 'Put lod_0 into GPU vertex order now, without generating LODs. The button clears once the level is in order'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        if mesh_job_busy():
            return False
        obj = lod_subject(context.active_object)
        if not native_available() or obj is None or obj.type != 'MESH':
            return False
        return can_optimize_lod0(context, _optimize_target(context, obj))

    def execute(self, context):
        lod0 = _optimize_target(context, lod_subject(context.active_object))
        if lod0 is None:
            self.report({'ERROR'}, ui_text.render('No lod_0 to optimize.'))
            return {'CANCELLED'}
        was_edit = lod0.mode == 'EDIT' and context.active_object is lod0
        if was_edit:
            bpy.ops.object.mode_set(mode='OBJECT')
        try:
            reordered = mesh_ops.reorder_object_for_gpu(lod0)
        except Exception as exc:
            print(f'[LOD Generator] GPU order optimization failed on {lod0.name}: {exc}')
            self.report({'ERROR'}, ui_text.render(ui_text.message('{0}: GPU order failed - see System Console.', lod0.name)))
            return {'CANCELLED'}
        finally:
            if was_edit:
                bpy.ops.object.mode_set(mode='EDIT')
        if reordered:
            self.report({'INFO'}, ui_text.render(ui_text.message('{0} reordered for GPU', lod0.name)))
        else:
            self.report({'INFO'}, ui_text.render(ui_text.message('{0} is already in GPU order', lod0.name)))
        return {'FINISHED'}


class LODGENLIGHT_OT_lineup(bpy.types.Operator):
    bl_idname = 'lodgenlight.lineup'
    bl_label = 'Line Up LODs'
    bl_description = "Lay every LOD of this family out in a row, isolated in local view. Press again, move the preview slider or use 'Only This LOD' to restore"

    @classmethod
    def poll(cls, context):
        return not mesh_job_busy() and context.active_object is not None

    def execute(self, context):
        if mesh_job_busy():
            return {'CANCELLED'}
        props = context.scene.lodgen_light_props
        if props.lineup_active:
            _lineup_restore(context)
            return {'FINISHED'}
        obj = lod_subject(context.active_object)
        m = match_lod_name(obj.name)
        base = m.group(1) if m else obj.name
        family = reachable_family(context, find_lod_family(base))
        if len(family) < 2:
            self.report({'WARNING'}, ui_text.render('Nothing to line up - generate some LODs first.'))
            return {'CANCELLED'}
        subtrees = {i: subtree_objects(family[i]) for i in family}
        spacing = max((_subtree_width_x(subtrees[i]) for i in family), default=0.0)
        if spacing <= 1e-06:
            spacing = 1.0
        spacing *= 1.2
        for o in context.view_layer.objects:
            o.select_set(False)
        share, jobs = ({}, [])
        for k, idx in enumerate(sorted(family)):
            dx = k * spacing
            for member in subtrees[idx]:
                if in_view_layer(context, member):
                    member.hide_set(False)
                    member.select_set(True)
                own = dx
                if dx and _rig_bound(member) and _add_lineup_offset(member, dx):
                    own = 0.0
                share[member] = own
                if own != share.get(member.parent, 0.0):
                    member[LINEUP_PROP] = [c for row in member.matrix_world for c in row]
                    mw = member.matrix_world.copy()
                    mw.translation = mw.translation + Vector((own, 0.0, 0.0))
                    jobs.append((member, mw))
        _set_world_in_order(context, jobs)
        context.view_layer.objects.active = family[min(family)]
        space = getattr(context, 'space_data', None)
        if space is not None and space.type == 'VIEW_3D' and (space.local_view is None):
            try:
                bpy.ops.view3d.localview(frame_selected=True)
            except Exception as exc:
                print(f'[LOD Generator] Could not enter local view: {exc}')
        props.lineup_active = True
        return {'FINISHED'}


class LODGENLIGHT_OT_isolate(bpy.types.Operator):

    @classmethod
    def poll(cls, context):
        return not mesh_job_busy()
    bl_idname = 'lodgenlight.isolate'
    bl_label = 'Only This LOD'
    bl_description = "Hide every other LOD in this family. Use 'Show All LODs' to undo"
    lod_index: bpy.props.IntProperty()

    def execute(self, context):
        if mesh_job_busy():
            return {'CANCELLED'}
        _lineup_restore(context)
        obj = lod_subject(context.active_object)
        if obj is None:
            self.report({'WARNING'}, ui_text.render('No active object.'))
            return {'CANCELLED'}
        families = _preview_families(context, obj)
        target = families[0].get(self.lod_index) if families else None
        if target is None:
            self.report({'WARNING'}, ui_text.render(ui_text.message("LOD {0} doesn't exist yet - generate it first.", self.lod_index)))
            return {'CANCELLED'}
        shown = []
        for family in families:
            idx_on = self.lod_index if family is families[0] else _preview_level(family, self.lod_index)
            for idx, o in family.items():
                o.hide_set(idx != idx_on)
            if idx_on is not None:
                shown.append(family[idx_on])
        for o in context.view_layer.objects:
            o.select_set(o in shown)
        context.view_layer.objects.active = target
        context.scene.lodgen_light_props.lod_preview = self.lod_index
        return {'FINISHED'}


class LODGENLIGHT_OT_dismiss_note(bpy.types.Operator):
    bl_idname = "lodgenlight.dismiss_note"
    bl_label = "Close"
    bl_description = "Close this notice. It comes back when what it reports changes"
    bl_options = {'INTERNAL'}

    key: bpy.props.StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        _dismissed_notes.add(self.key)
        _redraw_ui(context)
        return {'FINISHED'}


class LODGENLIGHT_OT_show_all(bpy.types.Operator):

    @classmethod
    def poll(cls, context):
        return not mesh_job_busy()
    bl_idname = 'lodgenlight.show_all'
    bl_label = 'Show All LODs'
    bl_description = "Unhide every LOD in this object's family"

    def execute(self, context):
        if mesh_job_busy():
            return {'CANCELLED'}
        obj = lod_subject(context.active_object)
        if obj is None:
            self.report({'WARNING'}, ui_text.render('No active object.'))
            return {'CANCELLED'}
        for family in _preview_families(context, obj):
            for o in family.values():
                o.hide_set(False)
        return {'FINISHED'}


class LODGENLIGHT_OT_remove_materials_open(bpy.types.Operator):

    @classmethod
    def poll(cls, context):
        return not mesh_job_busy()
    bl_idname = 'lodgenlight.remove_materials_open'
    bl_label = 'Remove Materials'
    bl_description = 'Pick materials to take out of the far LODs'
    bl_options = {'INTERNAL'}

    def execute(self, context):
        if mesh_job_busy():
            return {'CANCELLED'}
        props = context.scene.lodgen_light_props
        props.show_remove_materials = not props.show_remove_materials
        _redraw_ui(context)
        return {'FINISHED'}


VERSION = bl_info["version"]


SMOOTH_ANGLE_DEFAULT = math.radians(45.0)


class LODGENLIGHT_OT_restore_defaults(bpy.types.Operator):

    @classmethod
    def poll(cls, context):
        return not mesh_job_busy()
    bl_idname = 'lodgenlight.restore_defaults'
    bl_label = 'Restore Defaults'
    bl_description = 'Put every setting in this panel back to the value it ships with. Only the settings - no object is touched, and Ctrl+Z brings the old ones back'
    bl_options = {'REGISTER', 'UNDO'}

    @staticmethod
    def _reset(struct):
        """property_unset() restores the declared default, so each slot gets
        its own starting Mode and percentage rather than a shared one."""
        for prop in struct.bl_rna.properties:
            if prop.identifier == 'rna_type' or prop.is_readonly:
                continue
            if prop.type in {'POINTER', 'COLLECTION'}:
                continue
            try:
                struct.property_unset(prop.identifier)
            except Exception as exc:
                print(f'[LOD Generator] could not reset {prop.identifier}: {exc}')

    def execute(self, context):
        if mesh_job_busy():
            return {'CANCELLED'}
        _lineup_restore(context)
        props = context.scene.lodgen_light_props
        for i in range(1, MAX_LODS + 1):
            self._reset(getattr(props, f'lod_{i}'))
        self._reset(props)
        _SOURCE_SCANS.clear()
        self.report({'INFO'}, ui_text.render('Settings restored to defaults.'))
        return {'FINISHED'}


class LightAddonPreferences(bpy.types.AddonPreferences):
    bl_idname = __name__
    check_updates: bpy.props.BoolProperty(name='Check Updates', default=True, description='Once a day, ask the product site whether a newer version exists. One small request on a background thread, nothing is downloaded or installed and no data about you is sent. Works the same offline')
    latest_version: bpy.props.StringProperty(default='')
    latest_url: bpy.props.StringProperty(default='')
    last_update_check: bpy.props.StringProperty(default='')
    check_duplicate_faces: bpy.props.BoolProperty(name='Check for Duplicated Surfaces', default=True, description='Scan the source for triangles sharing all three positions before simplifying. Slow on very dense meshes. Turn off if you know the geometry has none - the warning and the removal below go with it')
    remove_duplicate_faces: bpy.props.BoolProperty(name='Drop Duplicated Faces', default=True, description='Before simplifying, keep one triangle per set of three positions. Coincident copies (a surface duplicated for a second material) lock each other in meshoptimizer and never collapse. After simplifying, drop a triangle laid onto another of the same material. Buffers only - the source mesh is not touched')
    fill_new_holes: bpy.props.BoolProperty(name='Fill Holes Opened by Simplification', default=True, description='A border loop on the LOD with no hole of the source under it was opened by the collapse (a pruned patch, a sliver gone degenerate) and is closed. Real openings stay. Buffers only - the source mesh is not touched')
    check_unwrapped_uv: bpy.props.BoolProperty(name='Check UV Maps', default=True, description='Scan every UV map of the source for the never-unwrapped layout that blocks simplification. Slow on very dense meshes. Turn off if you know the maps are unwrapped - the warning and the option below go with it')
    uv_by_order: bpy.props.BoolProperty(name='Match UV Maps by Order', default=True, description="Simplify Parts Together lines the parts' UV maps up by position, the way engines read them: a car from Blender and wheels from 3ds Max name the same channel differently. Off: by name")
    merge_by_distance: bpy.props.BoolProperty(name='Merge by Distance', default=True, description="Weld coincident vertices on the result (Blender's Merge by Distance). UVs and normals are stored per face-corner, so welding does not blend them")
    merge_distance: bpy.props.FloatProperty(name='Merge Threshold', default=0.0001, min=0.0, max=0.01, precision=5, description='Keep small: a large value welds intentionally separate geometry across thin gaps')
    screen_height: bpy.props.IntProperty(name='Screen Height', default=1440, min=120, max=16384, subtype='PIXEL', description='Vertical resolution the distance target is judged at')
    camera_fov: bpy.props.FloatProperty(name='Camera FOV', default=math.radians(60.0), min=math.radians(1.0), max=math.radians(170.0), subtype='ANGLE', description="Vertical field of view of the game camera, as Unity and UNIGINE set it. Unreal's 90 horizontal at 16:9 is about 59 vertical")
    skip_unwrapped_uv: bpy.props.BoolProperty(name='Ignore Unwrapped UV Maps', default=True, description='A UV map that was added but never unwrapped holds the unit square on every face, which locks almost every vertex and blocks simplification entirely. With this on such a map is left out of the simplification and the LOD gets it back unchanged')
    check_silhouette: bpy.props.BoolProperty(name='Check Silhouette', default=True, description="Compare each level's volume and size with the source and warn in the panel when the shape collapsed. A message only, the LOD is not changed. Off skips the measurement")
    keep_original: bpy.props.BoolProperty(name="Don't Touch Original", default=False, description='Generate from a copy. The original keeps its name, its mesh and its vertex order, and is hidden in the viewport and in renders')
    restore_edit_mode: bpy.props.BoolProperty(name='Return to Edit Mode', default=True, description='Generating leaves Edit Mode, since regeneration replaces the object. With this on, Edit Mode is re-entered on it afterwards')
    lod_suffix: bpy.props.StringProperty(name='LOD Name Suffix', default=DEFAULT_LOD_SUFFIX, description="Text between the base name and the LOD index ('_lod_' gives 'Cube_lod_1'). Existing LODs are not renamed and stop being recognized as a family")
    lod_collections: bpy.props.BoolProperty(name='Collection per LOD Level', default=False, description='Each LOD level goes into its own collection, <top object><suffix><N>, for exporters that read LODs by collection (MSFS: Collections mode)')
    def draw(self, context):
        layout = self.layout
        head = layout.row(align=True)
        head.prop(self, 'check_updates')
        head.operator('lodgenlight.check_updates', text='', icon='FILE_REFRESH')
        row = layout.row()
        row.label(text=f"SimplyFive Light {'.'.join((str(x) for x in VERSION))}", text_ctxt=translations.CONTEXT)
        if update_available(self):
            alert = row.row()
            alert.alert = True
            alert.label(text=ui_text.render(ui_text.message('{0} available!', self.latest_version)), translate=False)
            alert.operator('wm.url_open', text='Download', icon='IMPORT', text_ctxt=translations.CONTEXT).url = self.latest_url or URL_WEBSITE
        elif self.latest_version:
            row.label(text='up to date', icon='CHECKMARK', text_ctxt=translations.CONTEXT)
        elif self.last_update_check:
            row.label(text='no version published yet', icon='INFO', text_ctxt=translations.CONTEXT)
        links = layout.row(align=True)
        links.scale_y = 1.2
        links.operator('wm.url_open', text='User Manual', icon='HELP', text_ctxt=translations.CONTEXT).url = URL_MANUAL
        links.operator('wm.url_open', text='Website', icon='URL', text_ctxt=translations.CONTEXT).url = URL_WEBSITE
        links.operator('wm.url_open', text='Telegram', icon='COMMUNITY', text_ctxt=translations.CONTEXT).url = URL_TELEGRAM
        layout.separator()
        workflow = layout.column()
        workflow.enabled = not mesh_job_busy()
        self.draw_workflow(workflow)
        layout.separator()
        credits = layout.column(align=True)
        credits.label(text='Uses meshoptimizer by Arseny Kapoulkine (MIT License).', icon='INFO', text_ctxt=translations.CONTEXT)
        credits.label(text='https://github.com/zeux/meshoptimizer', text_ctxt=translations.CONTEXT)
        layout.label(text='Simplification library: ready' if native_available() else 'Simplification library not found', icon='CHECKMARK' if native_available() else 'ERROR', text_ctxt=translations.CONTEXT)

    def draw_workflow(self, layout):
        split = layout.split(factor=0.5)
        left, right = (split.column(), split.column())
        box = right.box()
        box.label(text='Naming', icon='SORTALPHA', text_ctxt=translations.CONTEXT)
        box.prop(self, 'lod_suffix')
        box.label(text='MSFS: use _LOD0 for Cube_LOD00, Cube_LOD01, ...', text_ctxt=translations.CONTEXT)
        box.prop(self, 'lod_collections')
        region = getattr(bpy.context, 'region', None)
        _draw_wrapped(box, 'Generated objects are named <object><suffix><N>. The original becomes <object><suffix>0 on the first Generate.', region.width / 2.0 - 80.0 if region else 0.0, icon='INFO')
        box = left.box()
        box.label(text='Source Checks', icon='VIEWZOOM', text_ctxt=translations.CONTEXT)
        box.prop(self, 'check_duplicate_faces')
        sub = box.row()
        sub.enabled = self.check_duplicate_faces
        sub.separator(factor=2.0)
        sub.prop(self, 'remove_duplicate_faces')
        box.prop(self, 'check_unwrapped_uv')
        sub = box.row()
        sub.enabled = self.check_unwrapped_uv
        sub.separator(factor=2.0)
        sub.prop(self, 'skip_unwrapped_uv')
        box.prop(self, 'check_silhouette')
        box.prop(self, 'fill_new_holes')
        box = left.box()
        box.label(text='Mesh', icon='MESH_DATA', text_ctxt=translations.CONTEXT)
        box.prop(self, 'merge_by_distance')
        sub = box.row()
        sub.enabled = self.merge_by_distance
        sub.separator(factor=2.0)
        sub.prop(self, 'merge_distance')
        box.prop(self, 'uv_by_order')
        box = right.box()
        box.label(text='Behavior', icon='PREFERENCES', text_ctxt=translations.CONTEXT)
        box.prop(self, 'keep_original')
        box.prop(self, 'restore_edit_mode')
        box = right.box()
        box.label(text='Distance Target', icon='CAMERA_DATA', text_ctxt=translations.CONTEXT)
        col = box.column(align=True)
        col.prop(self, 'screen_height')
        col.prop(self, 'camera_fov')


@bpy.app.handlers.persistent
def _drop_session_globals(*args):
    global _generating, _generate_busy
    _generating = _generate_busy = False
    _GEN_JOB.update(progress=0.0, kind='')
    _dismissed_notes.clear()
    _LOD_SWITCH['key'] = None
    _cancel_deferred_calls()


@bpy.app.handlers.persistent
def _migrate_light(*args):
    # The old scene-level weld controls now live in Preferences. Seed them
    # from the open scene only if the user has not chosen new values yet.
    prefs = _addon_prefs()
    current = getattr(bpy.context.scene, 'lodgen_light_props', None)
    if prefs is not None and current is not None:
        for key in ('merge_by_distance', 'merge_distance'):
            if key in current and not prefs.is_property_set(key):
                setattr(prefs, key, current[key])
    for scene in bpy.data.scenes:
        if scene.library:
            continue
        props = scene.lodgen_light_props
        for i in range(1,MAX_LODS+1):
            slot = getattr(props,f'lod_{i}')
            if not slot.is_property_set('normals_mode') and slot.get('use_smooth_normals',False):
                slot.normals_mode = 'RECALC_SMOOTH'
                slot.smooth_angle = slot.get('smooth_crease_angle',SMOOTH_ANGLE_DEFAULT)
            # Mode internals are fixed in Light, including old saved scenes.
            _on_mode_change(slot,bpy.context)
    _arm_uv_repair()


class LODGENLIGHT_OT_set_mode(bpy.types.Operator):

    @classmethod
    def poll(cls, context):
        return not mesh_job_busy()
    bl_idname = 'lodgenlight.set_mode'
    bl_label = 'Set Mode'
    bl_options = {'UNDO', 'INTERNAL'}
    lod_index: bpy.props.IntProperty(min=1, max=5)
    mode: bpy.props.StringProperty()

    @classmethod
    def description(cls, context, properties):
        text = next((x[2] for x in MODE_ITEMS if x[0] == properties.mode), '')
        return translations.pgettext_tip(text)

    def execute(self, context):
        if mesh_job_busy():
            return {'CANCELLED'}
        props = context.scene.lodgen_light_props
        if self.mode not in FACTORY_MODE_PRESETS:
            return {'CANCELLED'}
        if props.simplify_together and self.mode == 'VERY_AGGRESSIVE_ALT':
            return {'CANCELLED'}
        getattr(props, f'lod_{self.lod_index}').simplify_mode = self.mode
        return {'FINISHED'}


class LODGENLIGHT_OT_set_normals(bpy.types.Operator):

    @classmethod
    def poll(cls, context):
        return not mesh_job_busy()
    bl_idname = 'lodgenlight.set_normals'
    bl_label = 'Normals'
    bl_options = {'UNDO', 'INTERNAL'}
    lod_index: bpy.props.IntProperty(min=1, max=5)
    mode: bpy.props.StringProperty()

    @classmethod
    def description(cls, context, properties):
        text = next((x[2] for x in NORMAL_ITEMS if x[0] == properties.mode), '')
        return translations.pgettext_tip(text)

    def execute(self, context):
        if mesh_job_busy():
            return {'CANCELLED'}
        if self.mode not in {x[0] for x in NORMAL_ITEMS}:
            return {'CANCELLED'}
        getattr(context.scene.lodgen_light_props, f'lod_{self.lod_index}').normals_mode = self.mode
        return {'FINISHED'}


MODE_MENUS = _make_menus('LODGENLIGHT_MT_mode','Mode',_draw_mode_menu)


NORMAL_MENUS = _make_menus('LODGENLIGHT_MT_normals','Normals',_draw_normals_menu)


class LODGENLIGHT_OT_remove_level(bpy.types.Operator):
    bl_idname = 'lodgenlight.remove_level'
    bl_label = 'Remove LOD from Chain'
    bl_description = 'Remove this level from the settings and shift later levels up. Existing objects stay in the scene'
    bl_options = {'UNDO', 'INTERNAL'}
    lod_index: bpy.props.IntProperty(min=1, max=5)

    @classmethod
    def poll(cls, context):
        return not mesh_job_busy() and context.scene.lodgen_light_props.lod_count > 1

    def execute(self, context):
        if mesh_job_busy():
            return {'CANCELLED'}
        props = context.scene.lodgen_light_props
        if self.lod_index > props.lod_count:
            return {'CANCELLED'}
        fields = [p.identifier for p in props.lod_1.bl_rna.properties if p.identifier != 'rna_type' and (not p.is_readonly) and (not p.identifier.startswith('result_'))]
        snapshots = []
        for i in range(self.lod_index + 1, props.lod_count + 1):
            src = getattr(props, f'lod_{i}')
            values = {}
            for field in fields:
                value = getattr(src, field)
                prop = src.bl_rna.properties[field]
                if field == 'simplify_mode':
                    value = stored_mode_number(src)
                elif prop.type == 'ENUM':
                    value = prop.enum_items[value].value
                values[field] = value
            snapshots.append(values)
        for i in range(self.lod_index, props.lod_count + 1):
            dst = getattr(props, f'lod_{i}')
            LODGENLIGHT_OT_restore_defaults._reset(dst)
            if i - self.lod_index < len(snapshots):
                for key, value in snapshots[i - self.lod_index].items():
                    dst[key] = value
        props.lod_count -= 1
        return {'FINISHED'}


class VIEW3D_PT_lod_generator_light(bpy.types.Panel):
    bl_label='SimplyFive Light %s' % '.'.join(str(x) for x in VERSION)
    bl_idname='VIEW3D_PT_lod_generator_light'
    bl_space_type='VIEW_3D'
    bl_region_type='UI'
    bl_category='LODS'

    def draw(self,context):
        layout = _Greyed(self.layout) if mesh_job_busy() else self.layout
        props=context.scene.lodgen_light_props
        tabs=layout.row(align=True);tabs.scale_y=1.3
        tabs.prop(props,'panel_tab',expand=True)
        for text,icon,tip in (('Remesh','MOD_REMESH','Rebuild the surface on a voxel grid, then simplify it'),('Vegetation','STRANDS','Crown cage for foliage normals')):
            disabled=tabs.row(align=True);disabled.enabled=False
            disabled.operator('lodgenlight.pro_only',text=text,icon=icon, text_ctxt=translations.CONTEXT).tip=tip
        obj=lod_subject(context.active_object)
        if obj is None or obj.type!='MESH':
            layout.label(text='Select a mesh object.',icon='INFO', text_ctxt=translations.CONTEXT);return
        match=match_lod_name(obj.name)
        base=match.group(1) if match else obj.name
        family=reachable_family(context,find_lod_family(base))
        lod0=family.get(0)
        row=layout.row(align=True);row.label(text=lod_name(base,0),icon='MESH_DATA',translate=False)
        tag=row.row();tag.alignment='RIGHT';tag.label(text='Source Mesh', text_ctxt=translations.CONTEXT)
        draw_gpu_order_state(row,context,base,family)
        row=layout.row(align=True)
        slider=row.row(align=True);slider.enabled=not props.lod_auto_switch
        slider.prop(props,'lod_preview',slider=True)
        row.operator('lodgenlight.lineup',text='',icon='MOD_ARRAY',depress=props.lineup_active, text_ctxt=translations.CONTEXT)
        row.prop(props,'lod_auto_switch',text='',icon='VIEW_CAMERA', text_ctxt=translations.CONTEXT)
        if props.lod_auto_switch:
            levels=[i for i in sorted(family) if 1<=i<=MAX_LODS]
            if levels:
                dist=layout.split(factor=0.25,align=True);dist.label(text='Distance', text_ctxt=translations.CONTEXT)
                fields=dist.row(align=True)
                for i in levels:fields.prop(props,'lod_switch_distances',index=i-1,text='', text_ctxt=translations.CONTEXT)
                layout.prop(props,'lod_distance_scale')
        prefs=_addon_prefs()
        if prefs:layout.prop(prefs,'keep_original')
        row=layout.row(align=True)
        row.scale_y=1.5
        isolated=lod0 is not None and not lod0.hide_get() and all(o.hide_get() for j,o in family.items() if j!=0)
        row.operator('lodgenlight.isolate',text='Only This LOD',icon='HIDE_OFF',depress=isolated, text_ctxt=translations.CONTEXT).lod_index=0
        row.operator('lodgenlight.show_all',text='Show All LODs',icon='RENDERLAYERS', text_ctxt=translations.CONTEXT)
        layout.separator()
        layout.operator('lodgenlight.restore_defaults',icon='LOOP_BACK')
        layout.column(align=True).prop(props,'lod_count')
        for i in range(1,props.lod_count+1):
            slot=getattr(props,f'lod_{i}')
            box=layout.box();box.context_pointer_set('simplyfive_light_chain_slot',slot)
            tight=box.column(align=True)
            header=_level_header_controls(tight,context,props,base,i,family.get(i))
            unit=header.row(align=True);unit.ui_units_x=7.0;unit.prop(slot,'target_mode',expand=True)
            header.separator(factor=0.5)
            field=header.row(align=True);field.ui_units_x=5.8
            field.prop(slot,{'PERCENT':'percent','TRIANGLES':'target_tris','DISTANCE':'target_distance'}[slot.target_mode],text='', text_ctxt=translations.CONTEXT)
            if slot.target_mode=='DISTANCE':
                draw_distance_hint(tight,context,slot,lod0 or obj,i)
                tight.prop(slot,'distance_max_tris')
            current=family.get(i)
            isolated=current is not None and not current.hide_get() and all(o.hide_get() for j,o in family.items() if j!=i)
            tight.separator(factor=0.6)
            row=tight.row(align=True);row.scale_y=1.5
            row.operator('lodgenlight.isolate',text='Only This LOD',icon='HIDE_OFF',depress=isolated, text_ctxt=translations.CONTEXT).lod_index=i
            gen=row.row(align=True);gen.alert=current is None
            gen.operator('lodgenlight.generate_single',text='Generate This LOD',icon='FILE_REFRESH' if current else 'ADD', text_ctxt=translations.CONTEXT).lod_index=i
            draw_result_box(tight,context,slot,base,i)
            tight.separator(factor=0.6)
            row=tight.split(factor=0.25,align=True);row.label(text='Mode:', text_ctxt=translations.CONTEXT)
            row.menu(f'LODGENLIGHT_MT_mode_{i}',text=next(x[1] for x in MODE_ITEMS if x[0]==slot.simplify_mode), text_ctxt=translations.CONTEXT)
            draw_careful_reduction_warning(tight,context,slot,lod0 or obj,base,i)
            tight.separator(factor=0.6)
            draw_normals_props(tight,slot,props)
            tight.separator(factor=0.6)
            details=tight.column().box()
            heading=details.row(align=True)
            heading.active=False  # Dim the caption without disabling the fold.
            heading.prop(slot,'show_details',icon='TRIA_DOWN' if slot.show_details else 'TRIA_RIGHT',emboss=False)
            if slot.show_details:_draw_pro_details(details,slot,i)
        draw_remove_materials(layout,context,obj,props)
        # The mask is a separate workflow, between two full-size gaps.
        layout.separator()
        mask=layout.column(align=True)
        mask.prop(props,'use_vcolor_importance')
        if props.use_vcolor_importance:
            mask.prop(props,'importance_source')
            if props.importance_source=='VGROUP':mask.prop_search(props,'importance_vgroup',obj,'vertex_groups')
            mask.prop(props,'vcolor_importance_weight',slider=True)
            locked=mask.row();locked.enabled=False;locked.prop(props,'use_vcolor_lock')
        layout.separator()
        col=layout.column(align=True)
        blockers=together_blockers(props)
        if blockers and not props.simplify_together:
            col.label(text='Simplify Parts Together: off (Finish with Decimate)',icon='INFO', text_ctxt=translations.CONTEXT)
        else:col.prop(props,'simplify_together')
        if props.simplify_together and not blockers:
            row=col.row(align=True);row.prop(props,'together_scope',text='', text_ctxt=translations.CONTEXT)
            count=row.row(align=True);count.ui_units_x=2.5
            count.label(text=str(len(together_sources(context,obj,props.together_scope))),icon='MESH_DATA',translate=False)
        if blockers or props.simplify_together:col.separator()
        col.prop(props,'use_error_absolute');col.prop(props,'use_multi_uv')
        col.prop(props,'fill_holes')
        if props.fill_holes:col.prop(props,'fill_holes_size',slider=True)
        if native_build.has_gpu_optimize():col.prop(props,'gpu_optimize')
        _draw_skin_warning(layout,obj)
        layout.separator()
        draw_generate_button(layout)
        for text in (props.coincident_note if props.coincident_for==base else '',
                     props.unwrapped_uv_note if props.coincident_for==base else '',
                     props.hierarchy_note if props.hierarchy_note_for==base else '',
                     props.rename_note if _rename_owns(props,base) else ''):
            if text:
                box=layout.box()
                for line in text.splitlines():box.label(text=ui_text.render(line),icon='INFO',translate=False)
        layout.separator()
        _draw_queue_mirror(layout,props)


class LODGENLIGHT_PG_task_mirror(bpy.types.PropertyGroup):
    """A task row, declared so template_list has a collection to point at.
    The collection is never filled: the queue itself is a Pro feature, and an
    empty list area is what Pro shows before anything is queued."""
    name: bpy.props.StringProperty(name="Object", default="")


class LODGENLIGHT_UL_tasks(bpy.types.UIList):
    """Pro's task list. draw_item is never reached - the collection stays
    empty - but a UIList without one is not a UIList."""

    def draw_item(self, context, layout, data, item, icon, active_data,
                   active_propname, index):
        layout.label(text=getattr(item, "name", ""), icon='MESH_DATA', text_ctxt=translations.CONTEXT)


class LODGENLIGHT_OT_pro_only(bpy.types.Operator):
    """Stands in for a Pro control inside a greyed mirror.

    layout.operator raises on an unregistered idname, so a mirror cannot name
    lodgen.task_add or a preset that does not exist here. The block it sits in
    is disabled, so this never runs; it answers honestly if it ever does.

    Every row sets its own `tip`, because one fixed bl_description would put
    "part of the batch queue" on a Scan preset."""
    bl_idname = 'lodgenlight.pro_only'
    bl_label = 'Available in SimplyFive Pro'
    bl_description = 'Available in SimplyFive Pro'
    tip: bpy.props.StringProperty(default='', options={'HIDDEN'})

    @classmethod
    def description(cls, context, properties):
        heading = translations.pgettext_tip(cls.bl_description)
        detail = properties.tip
        if not detail or detail == cls.bl_description:
            return heading
        return heading + '\n\n' + translations.pgettext_tip(detail)

    def execute(self, context):
        self.report({'INFO'}, ui_text.render('This is a SimplyFive Pro feature.'))
        return {'CANCELLED'}


LightLodSlotProps1 = make_lod_slot_class("LightLodSlotProps1", 50.0, 'CAREFUL', 20.0)


LightLodSlotProps2 = make_lod_slot_class("LightLodSlotProps2", 20.0, 'STANDARD', 40.0)


LightLodSlotProps3 = make_lod_slot_class("LightLodSlotProps3", 10.0, 'STANDARD', 80.0)


LightLodSlotProps4 = make_lod_slot_class("LightLodSlotProps4", 5.0, 'AGGRESSIVE', 120.0)


LightLodSlotProps5 = make_lod_slot_class("LightLodSlotProps5", 1.0, 'VERY_AGGRESSIVE', 200.0)


class LightProps(bpy.types.PropertyGroup):
    lod_count: bpy.props.IntProperty(name='Number of LODs', default=3, min=1, max=MAX_LODS, description='How many LOD objects to generate')
    lod_preview: bpy.props.IntProperty(name='LOD Preview (distance)', default=0, min=0, max=MAX_LODS, description="Simulates distance: 0 = lod_0 (closest), higher = further LODs. Same effect as the 'Only This LOD' buttons", update=_on_lod_preview_change)
    lod_auto_switch: bpy.props.BoolProperty(name='Switch by Viewport Distance', default=False, update=_on_lod_auto_switch, description="The viewport camera picks the LOD shown: each level from its distance on, measured to lod_0's centre")
    lod_switch_distances: bpy.props.FloatVectorProperty(name='Distance', size=MAX_LODS + 1, default=(20.0, 40.0, 80.0, 120.0, 200.0, 300.0), min=0.0, soft_max=1000.0, unit='LENGTH', description='From this distance to the viewport camera on, this LOD is shown')
    lod_distance_scale: bpy.props.FloatProperty(name='Distance Scale', default=1.0, min=0.01, soft_max=10.0, description='Multiplies every LOD distance: above 1 the LODs switch further away')
    lod_1: bpy.props.PointerProperty(type=LightLodSlotProps1)
    lod_2: bpy.props.PointerProperty(type=LightLodSlotProps2)
    lod_3: bpy.props.PointerProperty(type=LightLodSlotProps3)
    lod_4: bpy.props.PointerProperty(type=LightLodSlotProps4)
    lod_5: bpy.props.PointerProperty(type=LightLodSlotProps5)
    show_remove_materials: bpy.props.BoolProperty(name='Remove Materials', default=False, description='Pick materials to take out of the far LODs')
    use_error_absolute: bpy.props.BoolProperty(name='Error Absolute (for multiple materials)', default=False, description='meshopt_SimplifyErrorAbsolute: Target Error becomes an absolute distance instead of relative to mesh extents')
    simplify_together: bpy.props.BoolProperty(name='Simplify Parts Together', default=False, description="Simplify the hierarchy's meshes as one mesh: where parts meet vertex to vertex, both sides reduce alike, no gaps. The percentage counts the whole asset. LOD preview and the LOD buttons switch every part")
    together_scope: bpy.props.EnumProperty(name='Parts', description='Which meshes go together', items=[('TREE', 'Whole Hierarchy', 'Every mesh under the topmost parent of the active object'), ('CHILDREN', 'Active and Children', 'The active mesh and the meshes below it')], default='TREE')
    gpu_optimize: bpy.props.BoolProperty(name='Optimize for GPU', default=False, description='Reorder triangles and vertices the way a GPU reads them: fewer vertex shader runs and less overdraw in the engine. Applies to every mesh of the family, lod_0 included - that one is your own object, so generating modifies it. Geometry is identical: nothing moves, only the order changes, and it is invisible in Blender. Applies to the whole batch: queue tasks do not store their own copy')
    lineup_active: bpy.props.BoolProperty(name='LOD Lineup Active', default=False, description="Internal state of the 'Line Up LODs' review mode")
    fill_holes: bpy.props.BoolProperty(name='Fill Holes', default=False, description='Before simplifying, close every hole smaller than Hole Size: the cracks and pinholes a scan carries, which lock the simplifier and leave hard edges and seams ending on them. Buffers only - the source mesh is not touched')
    fill_holes_size: bpy.props.FloatProperty(name='Hole Size', default=3.0, min=0.1, max=50.0, precision=1, subtype='PERCENTAGE', description="Largest hole still filled: its width as a share of the object's size. Real openings must stay above it")
    use_multi_uv: bpy.props.BoolProperty(name='Multiple UV Channels', default=True, description='Carry every UV map onto the LODs, with names and active/render flags. Seams of every map constrain simplification; a map that blocks it is named in the panel. Off: only the active map. Applies to the whole queue')
    coincident_note: bpy.props.StringProperty(default='')
    coincident_for: bpy.props.StringProperty(default='')
    unwrapped_uv_note: bpy.props.StringProperty(default='')
    hierarchy_note: bpy.props.StringProperty(default='')
    hierarchy_note_for: bpy.props.StringProperty(default='')
    rename_note: bpy.props.StringProperty(default='')
    rename_note_for: bpy.props.StringProperty(default='')
    blocking_uv_note: bpy.props.StringProperty(default='')
    blocking_uv_lever: bpy.props.StringProperty(default='')
    show_queue: bpy.props.BoolProperty(name='Batch Queue', default=False, description='Available in SimplyFive Pro\n\nQueue several objects and generate them in one run')
    tasks: bpy.props.CollectionProperty(type=LODGENLIGHT_PG_task_mirror)
    task_index: bpy.props.IntProperty(default=-1)
    use_vcolor_importance: bpy.props.BoolProperty(name='Importance Mask', default=False, description="Per-vertex importance map (1 = important, 0 = not): important areas cost more to collapse. Read from a color attribute or a vertex group. Needs 'Preserve UVs & Normals'")
    importance_source: bpy.props.EnumProperty(name='Mask Source', description='Where the importance mask is read from', items=[('VCOLOR', 'Vertex Color', 'Luminance of the active color attribute: white = important, black = unimportant. Painted in Vertex Paint mode'), ('VGROUP', 'Vertex Group', 'Weights of a named vertex group: 1 = important, 0 = unimportant. Painted in Weight Paint mode or assigned from a selection')], default='VCOLOR')
    importance_vgroup: bpy.props.StringProperty(name='Vertex Group', default='', description='Vertex group on the source object used as the importance mask')
    vcolor_importance_weight: bpy.props.FloatProperty(name='Importance Strength', default=0.5, min=0.0, max=1.0, description='Share of the painted vertices that get meshopt_SimplifyVertex_Priority, brightest first, which makes them expensive to collapse. 0.1 anchors a tenth of the mask, 1.0 all of it. A weight, not a guarantee - use Hard-Lock for that')
    queue_lod_preview: bpy.props.IntProperty(name='LOD Preview (distance)', default=0, min=0, max=MAX_LODS + 1, description='Available in SimplyFive Pro\n\nSwitches every enabled task in the queue at once: 0 = lod_0 (closest), higher = further LODs. Each family is clamped to its own last level, so a part with fewer LODs shows its furthest one instead of disappearing')
    panel_tab: bpy.props.EnumProperty(name='Panel Tab',items=[('LOD','LOD','Levels of detail','MOD_DECIM',0)],default='LOD',options={'SKIP_SAVE'})
    use_vcolor_lock: bpy.props.BoolProperty(name='Hard-Lock Above Threshold', default=False, description='Available in SimplyFive Pro\n\nAlso lock every vertex above the threshold outright, so it is never collapsed')


classes = [LightAddonPreferences,LightLodSlotProps1,LightLodSlotProps2,LightLodSlotProps3,LightLodSlotProps4,LightLodSlotProps5,
    LODGENLIGHT_PG_task_mirror,LightProps,LODGENLIGHT_OT_pro_only,LODGENLIGHT_UL_tasks,
    LODGENLIGHT_OT_set_mode,LODGENLIGHT_OT_set_normals,*MODE_MENUS,*NORMAL_MENUS,
    LODGENLIGHT_OT_restore_defaults,LODGENLIGHT_OT_generate,LODGENLIGHT_OT_generate_single,
    LODGENLIGHT_OT_remove_level,LODGENLIGHT_MT_level_actions,LODGENLIGHT_OT_view_lod_distance,
    LODGENLIGHT_OT_optimize_lod0,LODGENLIGHT_OT_lineup,LODGENLIGHT_OT_isolate,LODGENLIGHT_OT_show_all,
    LODGENLIGHT_OT_dismiss_note,LODGENLIGHT_OT_check_updates,LODGENLIGHT_OT_remove_materials_open,VIEW3D_PT_lod_generator_light]

_STATS_DRAW = [None]
STATS_TOP = 300
STATS_MARGIN = 16
STATS_SIZE = 11

def _draw_panel_stats():
    """Draw handler (POST_PIXEL, the 3D view's window region)."""
    import blf
    ctx = bpy.context
    area, region = (ctx.area, ctx.region)
    if area is None or region is None or region.type != 'WINDOW':
        return
    ui = next((r for r in area.regions if r.type == 'UI'), None)
    if ui is None or ui.width <= 1 or getattr(ui, 'active_panel_category', '') != VIEW3D_PT_lod_generator_light.bl_category:
        return
    props = getattr(ctx.scene, 'lodgen_light_props', None)
    if props is None:
        return
    try:
        me_obj = ctx.active_object if ctx.active_object and ctx.active_object.type == 'MESH' else None
    except Exception:
        return
    if me_obj is None:
        return
    sc = ctx.preferences.system.ui_scale
    right = region.width - (ui.width if ctx.preferences.system.use_region_overlap else 0) - STATS_MARGIN * sc
    lines = (ui_text.message('Active: {0}', me_obj.name), ui_text.message('{0} tris / {1} verts', mesh_tri_count(me_obj.data), len(me_obj.data.vertices)))
    fid = 0
    blf.size(fid, STATS_SIZE * sc)
    blf.enable(fid, blf.SHADOW)
    blf.shadow(fid, 3, 0.0, 0.0, 0.0, 0.8)
    blf.shadow_offset(fid, 1, -1)
    blf.color(fid, 0.92, 0.92, 0.92, 1.0)
    step = STATS_SIZE * sc * 1.6
    y = region.height - STATS_TOP * sc
    for text in lines:
        text = ui_text.render(text)
        w = blf.dimensions(fid, text)[0]
        blf.position(fid, right - w, y, 0)
        blf.draw(fid, text)
        y -= step
    blf.disable(fid, blf.SHADOW)
