"""Preserve authored MSFS export data without depending on its add-on.

Only the known object/mesh settings and references inside scene MSFS settings
are touched. Materials remain shared; geometry, arbitrary custom properties,
constraints and other Blender users are outside this adapter's scope.
"""
import bpy


OBJECT_FIELDS = ('msfs_override_unique_id', 'msfs_unique_id', 'msfs_export_transform')
MESH_FIELDS = ('msfs_softbody',)
TRANSFORM_FIELDS = ('reset_translation', 'reset_rotation', 'reset_scale')


def _copy_fields(source, target, fields):
    for key in fields:
        # Blender 5 stores registered RNA properties separately from obj.keys().
        # Use RNA when available, raw saved properties when the exporter is off.
        if source.bl_rna.properties.get(key) is not None:
            if key == 'msfs_export_transform':
                settings = getattr(source, key)
                if any(settings.is_property_set(f) for f in TRANSFORM_FIELDS):
                    for field in TRANSFORM_FIELDS:
                        setattr(getattr(target, key), field, getattr(settings, field))
            elif source.is_property_set(key):
                setattr(target, key, getattr(source, key))
            continue
        if key not in source:
            continue
        value = source[key]
        if hasattr(value, 'to_dict'):
            value = value.to_dict()
        # Replace the whole nested group, so an explicitly false/default field
        # on an existing LOD cannot inherit a true field from the source.
        if key in target:
            del target[key]
        target[key] = value


def copy_settings(source, target):
    """Inherit stored settings; on regeneration, overlay the existing LOD's.

    Raw ID properties also work when the exporter is disabled. Do not copy its
    default-colour cache tag: that describes the actual mesh's colour layers.
    """
    _copy_fields(source, target, OBJECT_FIELDS)
    if source.type == 'MESH' and target.type == 'MESH':
        _copy_fields(source.data, target.data, MESH_FIELDS)


def _replace_reference(container, key, old, new):
    value = container[key]
    if isinstance(value, bpy.types.ID):
        if value == old:
            container[key] = new
    elif hasattr(value, 'items'):
        for child in list(value.keys()):
            _replace_reference(value, child, old, new)
    elif isinstance(value, (list, tuple)):
        # CollectionProperty storage is a list of writable IDPropertyGroups.
        for child in value:
            if hasattr(child, 'items'):
                for field in list(child.keys()):
                    _replace_reference(child, field, old, new)


def replace_references(old, new):
    """Retarget only MSFS scene settings before deleting/parking an old LOD.

    Includes exporter LOD groups and presets, also in other scenes. Reverse this
    operation before deleting a rejected trial during API/Batch rollback. Avoid
    ID.user_remap: it would also change constraints, modifiers and parenting.
    """
    for scene in bpy.data.scenes:
        for prop in scene.bl_rna.properties:
            if prop.identifier.startswith('msfs_'):
                _replace_rna_reference(scene, prop, old, new)
        for key in list(scene.keys()):
            if key.startswith('msfs_'):
                _replace_reference(scene, key, old, new)


def _replace_rna_reference(owner, prop, old, new):
    if prop.type == 'POINTER':
        value = getattr(owner, prop.identifier)
        if isinstance(value, bpy.types.ID):
            if value == old:
                setattr(owner, prop.identifier, new)
        elif value is not None:
            for child in value.bl_rna.properties:
                if child.identifier != 'rna_type':
                    _replace_rna_reference(value, child, old, new)
    elif prop.type == 'COLLECTION':
        for item in getattr(owner, prop.identifier):
            for child in item.bl_rna.properties:
                if child.identifier != 'rna_type':
                    _replace_rna_reference(item, child, old, new)
