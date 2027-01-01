"""Disposable localhost HTTPS rehearsal. Requires openssl. No live calls."""
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import tempfile
import threading

from gateway import Gateway


def main():
    os.environ.pop('PRODUCK_API_KEY',None)
    with tempfile.TemporaryDirectory() as folder:
        cert,key = [str(Path(folder)/name) for name in ('local.crt','local.key')]
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',key,
                        '-out',cert,'-days','1','-subj','/CN=127.0.0.1','-addext','subjectAltName=IP:127.0.0.1'],
                       check=True,capture_output=True,timeout=30)
        tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version=ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(cert,key)
        client=ssl.create_default_context(cafile=cert)
        users={u:secrets.token_urlsafe(32) for u in ('first','second')}
        digests={u:hashlib.sha256(t.encode()).hexdigest() for u,t in users.items()}
        with Gateway(('127.0.0.1',0),'127.0.0.1',digests,tls) as srv:
            host,port=srv.server_address
            srv.expected_host=f'{host}:{port}'
            thread=threading.Thread(target=srv.serve_forever,daemon=True)
            thread.start()

            def call(path,body=None,user='first',expect=200):
                headers={'Origin':'https://'+srv.expected_host,'Content-Type':'application/json'}
                if user:
                    headers['Authorization']='Basic '+base64.b64encode((user+':'+users[user]).encode()).decode()
                con=http.client.HTTPSConnection(host,port,context=client,timeout=8)
                try:
                    con.request('GET' if body is None else 'POST',path,None if body is None else json.dumps(body),headers)
                    r=con.getresponse()
                    raw=r.read()
                    if r.status != expect:
                        raise RuntimeError(f'{path[:13]} returned {r.status}, expected {expect}')
                    if r.status==200 and path.startswith('/v1/'):
                        return json.loads(raw)
                finally:
                    con.close()
            try:
                call('/health',user=None,expect=401)
                for path in ('/','/app.js','/styles.css','/health'):
                    call(path)
                out=call('/v1/search',dict(query='Aurora battery',mode='fixture'))
                e=out['evidence'][0]
                path='/v1/evidence/'+e['id']
                call(path,user='second',expect=404)
                record=call(path)
                if record['snapshot'][e['start']:e['end']]!=e['passage']:
                    raise RuntimeError('snapshot mismatch')
                for text,label in [(e['passage'],'exact'),('This was never written.','absent')]:
                    status=call('/v1/citations/check',dict(evidence_id=e['id'],quote=text))
                    if status['quotation']!=label or status['integrity']!='verified':
                        raise RuntimeError('citation mismatch')
                print('PASS: trusted loopback TLS, authentication, UI assets, search, isolation, source span, exact and absent quotes')
            finally:
                srv.shutdown()
                thread.join()


if __name__=='__main__':
    main()
