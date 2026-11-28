"""Procedural Light regression fixture; only the temporary package is loaded."""
import hashlib
import json
import math
from pathlib import Path
import sys
import bpy
import addon_utils
import numpy as np

args=sys.argv[sys.argv.index('--')+1:]
package=Path(args[0]).resolve()
report=Path(args[1]).resolve()
sys.path.insert(0,str(package))
sf=addon_utils.enable('SimplyFiveLight',default_set=True)
assert sf is not None
bpy.context.preferences.use_preferences_save=False
prefs=bpy.context.preferences.addons['SimplyFiveLight'].preferences
prefs.check_updates=False
from SimplyFiveLight import native_probe,native_build,core_native
assert Path(native_build._native_lib._name).resolve().parent==package/'SimplyFiveLight'
for name in native_probe._PROBES:
    assert native_probe.passed(name),name
assert Path(core_native._load()._name).resolve().parent==package/'SimplyFiveLight'


def grid(name,offset=0):
    n=18
    co=[(x/(n-1)+offset,y/(n-1),.12*math.sin(x*.3)*math.cos(y*.25)) for y in range(n) for x in range(n)]
    faces=[]
    for y in range(n-1):
        for x in range(n-1):
            a=y*n+x
            faces.extend([(a,a+1,a+n+1),(a,a+n+1,a+n)])
    mesh=bpy.data.meshes.new(name)
    mesh.from_pydata(co,[],faces)
    obj=bpy.data.objects.new(name,mesh)
    bpy.context.collection.objects.link(obj)
    for uvname,scale in [('UVMap',1),('SecondUV',2)]:
        layer=mesh.uv_layers.new(name=uvname)
        for loop in mesh.loops:
            v=mesh.vertices[loop.vertex_index].co
            layer.data[loop.index].uv=(v.x*scale,v.y*scale)
    group=obj.vertex_groups.new(name='Importance')
    group.add(list(range(n*3)),1.0,'REPLACE')
    return obj


def snapshot(objects):
    rows=[]
    for obj in sorted(objects,key=lambda o:o.name):
        mesh=obj.data
        values=[]
        for collection,field,width,dtype in [(mesh.vertices,'co',3,np.float32),(mesh.loops,'vertex_index',1,np.int32),(mesh.loops,'normal',3,np.float32)]:
            out=np.empty(len(collection)*width,dtype=dtype)
            collection.foreach_get(field,out)
            assert np.all(np.isfinite(out))
            values.append(out.tobytes())
        for layer in mesh.uv_layers:
            uv=np.empty(len(layer.data)*2,dtype=np.float32)
            layer.data.foreach_get('uv',uv)
            assert np.all(np.isfinite(uv))
            values.append(uv.tobytes())
        groups=[[(g.group,g.weight) for g in v.groups] for v in mesh.vertices]
        values.append(json.dumps(groups).encode())
        rows.append({'name':obj.name,'triangles':sf.mesh_tri_count(mesh),'vertices':len(mesh.vertices),
                     'uv':len(mesh.uv_layers),'groups':[g.name for g in obj.vertex_groups],
                     'digest':hashlib.sha256(b''.join(values)).hexdigest()})
    return rows


result={}
cases=[(mode,'PRESERVE',False,False) for mode in ('CAREFUL','STANDARD','AGGRESSIVE','VERY_AGGRESSIVE')]
cases += [('STANDARD',normal,False,True) for normal in ('RECALC_SMOOTH','RECALC_LOOPS')]
cases += [('STANDARD','PRESERVE',True,True)]
for mode,normal,together,mask in cases:
    for obj in list(bpy.data.objects):bpy.data.objects.remove(obj,do_unlink=True)
    first=grid('Fixture')
    if together:
        second=grid('Part',1.0)
        second.parent=first
        second.select_set(True)
    first.select_set(True)
    bpy.context.view_layer.objects.active=first
    bpy.ops.lodgenlight.restore_defaults()
    props=bpy.context.scene.lodgen_light_props
    props.lod_count=1
    props.use_multi_uv=True
    props.use_vcolor_importance=mask
    props.importance_source='VGROUP'
    props.importance_vgroup='Importance'
    props.simplify_together=together
    props.lod_1.simplify_mode=mode
    props.lod_1.normals_mode=normal
    props.lod_1.percent=40
    if together:props.together_scope='TREE'
    assert bpy.ops.lodgenlight.generate()=={'FINISHED'}
    lods=[o for o in bpy.data.objects if o.type=='MESH' and o.name.endswith('_lod_1')]
    assert len(lods)==(2 if together else 1)
    assert all(sf.mesh_tri_count(o.data)>0 and len(o.data.uv_layers)==2 for o in lods)
    if mask:assert all('Importance' in o.vertex_groups for o in lods)
    result[f'{mode}:{normal}:together={together}:mask={mask}']=snapshot(lods)
sf.unregister()
sf.register()
assert native_build.native_available()
sf.unregister()
report.write_text(json.dumps({'ok':True,'cases':result,'native_probes':list(native_probe._PROBES)},indent=2),encoding='utf-8')
print('LIGHT_NATIVE_REGRESSIONS_OK')
