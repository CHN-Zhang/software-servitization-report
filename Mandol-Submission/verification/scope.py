from pathlib import Path
import subprocess,csv,collections
m=Path("Mandol")
def git(*args):return subprocess.check_output(["git","-C","Mandol",*args],stderr=subprocess.DEVNULL).decode().splitlines()
rows=[]
for r in git("diff","--numstat","6d7af4f"):
 a,d,path=r.split('\t')
 rows.append(['edited',path,int(a),int(d)])
for path in git('ls-files','--others','--exclude-standard'):
 if path.endswith('.py') and path.startswith(('src/','tests/','examples/')):
  rows.append([path.split('/')[0],path,len((m/path).read_bytes().splitlines()),0])
for file in ['final_eval.py','final_long.py','bench_long_v2.py','audit_long_v2.py','long_metrics.py']:
 rows.append(['experiment',file,len((Path('mandol-coursework')/file).read_bytes().splitlines()),0])
with Path(__file__).with_name('scope.csv').open('w',encoding='utf8',newline='') as f:
 w=csv.writer(f);w.writerow(['group','file','added','deleted']);w.writerows(rows)
for k in sorted(set(r[0] for r in rows)):
 a=[x for x in rows if x[0]==k];print(k,len(a),sum(x[2] for x in a),sum(x[3] for x in a))
