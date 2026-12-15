import re, shutil
s=open('/home/claude/tagconecta/index.html',encoding='utf-8').read()
s=re.sub(r'<meta name="claude:search"[^>]*>\n','',s)
a='<meta name="theme-color" content="#0B7A55">'
assert a in s
s=s.replace(a,a+'\n<link rel="manifest" href="manifest.webmanifest">\n<link rel="icon" href="icon-192.png">\n<link rel="apple-touch-icon" href="icon-192.png">')
open('index.html','w',encoding='utf-8').write(s)
shutil.copy('/home/claude/tagconecta/qrcode.js','qrcode.js')
