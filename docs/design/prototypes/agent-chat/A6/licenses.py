import json
from pathlib import Path
licenses={}
for entry in json.loads(Path('meta.json').read_text())['inputs']:
 p=Path(entry).resolve()
 if 'node_modules' not in p.parts:continue
 for parent in p.parents:
  if parent.name=='node_modules':break
  if (parent/'package.json').is_file():
   package=json.loads((parent/'package.json').read_text())
   if not package.get('name'):continue
   name=package['name']+' '+package['version']
   files=[x for x in parent.iterdir() if x.name.lower().startswith(('license','licence','copying')) and x.is_file()]
   if not files:print('missing',name)
   licenses[name]='\n'.join(f.read_text() for f in files) or str(package.get('license'))
   break
Path('NOTICE.txt').write_text('\n\n'.join(pkg+'\n'+licenses[pkg] for pkg in sorted(licenses)))
