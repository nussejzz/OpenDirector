from email.parser import BytesParser
from email.policy import default
import json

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
            fields[name] = part.get_content()
    return fields, files


class FakeOmni:
    """The async /v1/videos job API with a per-server latent cache of finished jobs."""

    def __init__(self, video):
        self.video, self.jobs, self.posts, self.cached = video, {}, [], set()

    def __call__(self, request):
        assert request.headers['authorization'] == 'Bearer token'
        path = request.url.path
        if request.method == 'POST' and path == '/v1/videos':
            fields, files = multipart(request)
            extra = json.loads(fields['extra_params'])
            self.posts.append((fields, files))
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
