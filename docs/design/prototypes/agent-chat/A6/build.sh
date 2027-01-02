set -eu
: "${R:?Set R to the project root}" "${S:?Set S to a directory with esbuild in node_modules}"
NODE_PATH="$R/apps/web/node_modules" "$S/node_modules/.bin/esbuild" app.jsx --alias:react="$R/apps/web/node_modules/react" --alias:react-dom="$R/apps/web/node_modules/react-dom" --bundle --jsx=automatic --metafile=meta.json --minify --define:process.env.NODE_ENV='"production"' --outfile=bundle.js --legal-comments=inline
python3 licenses.py
python3 - <<'PY'
from pathlib import Path
from base64 import b64encode
import json
def media(p):
 return 'data:'+{'.jpg':'image/jpeg','.png':'image/png','.webm':'video/webm'}[p.suffix]+';base64,'+b64encode(p.read_bytes()).decode()
assets={p.stem:media(p) for p in Path("assets").iterdir() if p.is_file() and not p.name.startswith('.')}
s='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data: blob:; media-src data: blob:"><title>曜核 · 对话栏 A6</title><style>'+Path('style.css').read_text()+'</style><div id="root"></div><script>window.MEDIA='+json.dumps(assets)+';'+Path('bundle.js').read_text().replace('</script','<\\/script')+'</script></html>'
import html
s=s.replace("</html>","<pre hidden>"+html.escape(Path("NOTICE.txt").read_text())+"</pre></html>")
Path('曜核-对话栏-A6.html').write_text(s)
PY
