from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
import argparse
import hmac
import json
import os
import sqlite3

from .domain import RouteCoordinator, InputError, RevisionConflict, canonical
from .engine import LiftDesk, fixture_at, sample_actor
from .confirmation.contracts import ConfirmationRefused


ENDPOINT = '/load-plan'
ROUTES = {'GET':['/healthz','/routes','/versions'],
          'POST':[ENDPOINT, ENDPOINT+'/batch', ENDPOINT+'/inspect','/publications','/rollback',
                  ENDPOINT+'/confirm', ENDPOINT+'/answer', ENDPOINT+'/confirmation', ENDPOINT+'/clarify',
                  '/confirmations', '/confirmation', '/clarify']}


def credentials(settings, demo):
    accounts = [(settings.get('OPERATOR_KEY',''),RouteCoordinator('operator',frozenset(), True))]
    supplied = json.loads(settings.get('READER_KEYS') or '{}')
    if not isinstance(supplied,dict):
        raise ValueError('READER_KEYS must be a JSON object')
    for secret, user in supplied.items():
        if len(secret) < 12 or not isinstance(user,dict) or not isinstance(user.get('roles',[]),list):
            raise ValueError('invalid reader credentials')
        roles = frozenset(user.get('roles',[]))
        name = user['id']
        if not isinstance(name,str) or not name or any(not isinstance(role,str) for role in roles):
            raise ValueError('invalid reader identity')
        accounts.append((secret,RouteCoordinator(name,roles)))
    if demo:
        accounts.append(('field-demo-local',sample_actor(demo)))
        accounts.append(('field-reader-local',RouteCoordinator('reader',frozenset(demo['roles']))))
    valid = [(key.encode('utf-8'), account) for key,account in accounts if key]
    if len({key for key,_ in valid}) != len(valid):
        raise ValueError('credential configured twice')
    return valid


def handler_for(engine, accounts):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'liftshare/1.0'

        def reply(self, code, document):
            payload = canonical(document).encode()
            self.send_response(code)
            self.send_header('Content-Type','application/json; charset=utf-8')
            self.send_header('Content-Length',str(len(payload)))
            self.send_header('Cache-Control','no-store')
            self.end_headers()
            self.wfile.write(payload)

        def actor(self):
            scheme, _, token = self.headers.get('Authorization','').partition(' ')
            if scheme.casefold() == 'bearer':
                for secret, identity in accounts:
                    if hmac.compare_digest(token.encode('utf-8'), secret):
                        return identity
            return None

        def do_GET(self):
            address = urlsplit(self.path).path
            if address == '/healthz':
                self.reply(HTTPStatus.OK,engine.store.status() | {'service':'liftshare'})
            elif address == '/routes':
                self.reply(HTTPStatus.OK,ROUTES)
            elif address == '/versions':
                caller = self.actor()
                if caller and caller.operator:
                    self.reply(HTTPStatus.OK,{'versions':engine.store.timeline()})
                else:
                    self.reply(HTTPStatus.FORBIDDEN,{'error':'operator credentials required'})
            else:
                self.reply(HTTPStatus.NOT_FOUND,{'error':'route not found'})

        def read_json(self):
            if self.headers.get_content_type() != 'application/json':
                raise InputError('application/json required')
            content = self.headers.get('Content-Length','')
            if not content.isdecimal() or not 0 < int(content) <= 512000:
                raise InputError('invalid body length')
            def invalid_constant(value):
                raise InputError(f'invalid number: {value}')
            return json.loads(self.rfile.read(int(content)), parse_constant=invalid_constant)

        def do_POST(self):
            address = urlsplit(self.path).path
            if address not in ROUTES['POST']:
                self.reply(HTTPStatus.NOT_FOUND,{'error':'route not found'})
                return
            caller = self.actor()
            if caller is None:
                self.reply(HTTPStatus.UNAUTHORIZED,{'error':'reader credentials required'})
                return
            restricted = address in ('/publications','/rollback',ENDPOINT+'/inspect')
            if restricted and not caller.operator:
                self.reply(HTTPStatus.FORBIDDEN,{'error':'operator credentials required'})
                return
            try:
                body = self.read_json()
                services = {ENDPOINT:lambda:engine.decide(body,caller), ENDPOINT+'/batch':lambda:engine.batch(body,caller),
                            ENDPOINT+'/inspect':lambda:engine.diagnostics(body,caller),
                            '/publications':lambda:engine.publish(body), '/rollback':lambda:engine.rollback(body),
                            ENDPOINT+'/confirm':lambda:engine.decide(body,caller),
                            ENDPOINT+'/answer':lambda:engine.decide(body,caller),
                            ENDPOINT+'/confirmation':lambda:engine.decide(body,caller),
                            ENDPOINT+'/clarify':lambda:engine.decide(body,caller),
                            '/confirmations':lambda:engine.decide(body,caller),
                            '/confirmation':lambda:engine.decide(body,caller),
                            '/clarify':lambda:engine.decide(body,caller)}
                answer = services[address]()
                code = HTTPStatus.CREATED if address=='/publications' else HTTPStatus.OK
                self.reply(code,answer)
            except ConfirmationRefused as exc:
                self.reply(HTTPStatus.CONFLICT, exc.document)
            except RevisionConflict as exc:
                self.reply(HTTPStatus.CONFLICT,{'error':str(exc)})
            except (InputError, json.JSONDecodeError, UnicodeDecodeError) as exc:
                self.reply(HTTPStatus.BAD_REQUEST,{'error':str(exc)})
            except sqlite3.OperationalError:
                self.reply(HTTPStatus.SERVICE_UNAVAILABLE,{'error':'state store temporarily unavailable'})

    return Handler


def server(engine, accounts, host, port):
    instance = ThreadingHTTPServer((host,port),handler_for(engine,accounts))
    instance.daemon_threads = True
    return instance


def main():
    options = argparse.ArgumentParser(description='旧家具循环运力匹配 HTTP decision service')
    options.add_argument('--bind',default='127.0.0.1')
    options.add_argument('--port',type=int,default=8000)
    options.add_argument('--db', default=os.environ.get('DECISION_DB','state/decisions.sqlite'))
    options.add_argument('--sample')
    args = options.parse_args()
    sample = fixture_at(args.sample) if args.sample else None
    clock = (lambda: sample['clock']) if sample else None
    desk = LiftDesk(args.db,clock)
    if sample:
        desk.seed(sample)
    with server(desk,credentials(os.environ,sample),args.bind,args.port) as running:
        print(f'liftshare ready at {args.bind}:{running.server_port}',flush=True)
        running.serve_forever()


if __name__ == '__main__':
    main()
