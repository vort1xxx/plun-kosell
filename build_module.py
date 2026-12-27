"""Deterministic source package. Only Python source, never runtime secrets."""
from pathlib import Path
import ast,json,hashlib,zipfile
ROOT=Path(__file__).resolve().parent
module='kosell_module'; version='1.0.0'
source={}
for p in sorted((ROOT/module).rglob('*.py')):
    rel=p.relative_to(ROOT).as_posix()
    if any(v in p.parts for v in ('module_settings','module_data','__pycache__')) or p.is_symlink():continue
    raw=p.read_bytes();ast.parse(raw,filename=rel);source[rel]=raw
assert module+'/__init__.py' in source
with zipfile.ZipFile(ROOT/'module.zip','w',zipfile.ZIP_DEFLATED) as z:
    for name,data in source.items():
        info=zipfile.ZipInfo(name,(1980,1,1,0,0,0));info.compress_type=zipfile.ZIP_DEFLATED;z.writestr(info,data)
manifest={'schema':1,'module':module,'version':version,'sha256':hashlib.sha256((ROOT/'module.zip').read_bytes()).hexdigest()}
(ROOT/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
with zipfile.ZipFile(ROOT/'KoSell-1.0.0-source.zip','w',zipfile.ZIP_DEFLATED) as z:
    for name,data in source.items():z.writestr('kosell-rental-main/'+name,data)
    for name in ('README.md','manifest.json','build_module.py','module.zip'):z.write(ROOT/name,'kosell-rental-main/'+name)
print(json.dumps(manifest));print(f'{len(source)} source files')
