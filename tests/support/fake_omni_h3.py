import argparse
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path

import httpx


def multipart(request):
    request.read()
    message = BytesParser(policy=default).parsebytes(
        b'Content-Type: ' + request.headers['content-type'].encode() + b'\r\n\r\n' + request.content)
    fields, files = {}, []
    for part in message.iter_parts():
        name = part.get_param('name', header='content-disposition')
        if part.get_filename():
            files.append((name, part.get_filename(), part.get_content_type()))
        else:
            fields[name] = part.get_payload(decode=True).decode()
    return fields, files


class FakeOmni:
    """The async /v1/videos job API with a per-server latent cache of finished jobs."""

    def __init__(self, video, *, token='token', adapter=None, merged=False):
        self.video, self.jobs, self.posts, self.cached = video, {}, [], set()
        self.token, self.adapter, self.merged = token, adapter, merged

    def __call__(self, request):
        if self.token is not None:
            assert request.headers['authorization'] == f'Bearer {self.token}'
        path = request.url.path
        if not path.startswith('/v1/videos'):
            return httpx.Response(404, json={'detail': 'Not Found'})
        if request.method == 'POST' and path == '/v1/videos':
            fields, files = multipart(request)
            extra = json.loads(fields['extra_params'])
            self.posts.append((fields, files))
            if refusal := self.lora_refusal(fields, extra):
                return httpx.Response(400, json={'detail': refusal})
            if 'continue_from' in extra and extra['continue_from'] not in self.cached:
                return httpx.Response(400, json={'detail': f"continue_from video {extra['continue_from']!r} is unknown or has not completed."})
            job = f'video_gen_{len(self.posts)}'
            self.jobs[job] = 0
            return httpx.Response(200, json={'id': job, 'status': 'queued'})
        job = path.split('/')[3]
        if path.endswith('/content'):
            return httpx.Response(200, content=self.video)
        if request.method == 'DELETE':
            return httpx.Response(200, json={'id': job, 'deleted': True})
        self.jobs[job] += 1
        if self.jobs[job] < 2:
            return httpx.Response(200, json={'id': job, 'status': 'in_progress'})
        self.cached.add(job)
        return httpx.Response(200, json={'id': job, 'status': 'completed'})

    def lora_refusal(self, fields, extra):
        if 'lora' not in fields:
            return None
        if self.merged:
            return 'per-request LoRA selection is rejected with --lora-application merged'
        value = json.loads(fields['lora'])
        paths = [item.get('local_path') or item.get('path') for item in (value if isinstance(value, list) else [value])]
        if self.adapter is None or self.adapter['path'] not in paths:
            return None
        sent = (fields.get('num_inference_steps'), fields.get('flow_shift'), extra.get('audio_flow_shift'))
        wanted = (self.adapter['steps'], self.adapter['flowShift'], self.adapter['audioFlowShift'])
        if sent[0] is None or int(sent[0]) != wanted[0] or sent[1] is None or float(sent[1]) != wanted[1] or sent[2] != wanted[2]:
            name = Path(self.adapter['path']).name
            return (f'{name} requires num_inference_steps={wanted[0]}, flow_shift={wanted[1]:g} and '
                    f'audio_flow_shift={wanted[2]:g}; the request does not match the loaded artifact.')
        return None


def serve(omni, port=0):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def handle_request(self):
            body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            if self.path == '/_log':
                reply = httpx.Response(200, json={'posts': [{'fields': fields, 'files': files} for fields, files in omni.posts]})
            else:
                request = httpx.Request(self.command, f'http://127.0.0.1{self.path}', headers=dict(self.headers), content=body)
                reply = omni(request)
            self.send_response(reply.status_code)
            self.send_header('Content-Type', reply.headers.get('content-type', 'application/octet-stream'))
            self.send_header('Content-Length', str(len(reply.content)))
            self.end_headers()
            self.wfile.write(reply.content)

        do_GET = do_POST = do_DELETE = handle_request

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Serve the fake vLLM-Omni H3 server over loopback HTTP.')
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--video', type=Path, required=True)
    parser.add_argument('--lora-path')
    parser.add_argument('--steps', type=int)
    parser.add_argument('--flow-shift', type=float)
    parser.add_argument('--audio-flow-shift', type=float)
    args = parser.parse_args()
    adapter = {'path': args.lora_path, 'steps': args.steps, 'flowShift': args.flow_shift,
               'audioFlowShift': args.audio_flow_shift} if args.lora_path else None
    server = serve(FakeOmni(args.video.read_bytes(), token=None, adapter=adapter), args.port)
    print('listening', server.server_address[1], flush=True)
    server.serve_forever()
