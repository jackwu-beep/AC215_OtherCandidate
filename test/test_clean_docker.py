import unittest

from test.clean_docker import cleanup_plan


def image(identifier, command, tags=None):
    return {'Id': identifier, 'RepoTags': tags or [], 'Config': {'Cmd': command}}


def container(identifier, image_id, project='inspectbeforebuy', service='rag', status='exited'):
    return {'Id': identifier, 'Image': image_id, 'State': {'Status': status},
            'Config': {'Labels': {'com.docker.compose.project': project,
                                  'com.docker.compose.service': service}}}


class DockerCleanupTests(unittest.TestCase):
    def test_preserves_qandq_tagged_images_and_unknown_images(self):
        images = [image('old-rag', ['uvicorn', 'inspectbeforebuy_rag.main:app']),
                  image('current-rag', ['uvicorn', 'inspectbeforebuy_rag.main:app'], ['inspectbeforebuy-rag:latest']),
                  image('qnq', ['uv', 'run', 'uvicorn', 'api.main:app']),
                  image('database', ['qdrant']), image('unknown', ['python', 'main.py'])]
        containers = [container('qnq-container', 'qnq', project='qandq-private-')]
        self.assertEqual(cleanup_plan(images, containers, 'inspectbeforebuy'),
                         {'containers': [], 'images': ['old-rag']})

    def test_removes_only_stopped_project_containers_referencing_old_images(self):
        images = [image('old-rag', ['uvicorn', 'inspectbeforebuy_rag.main:app']),
                  image('old-api', ['uvicorn', 'inspectbeforebuy_api.main:app']),
                  image('live-vision', ['uvicorn', 'inspectbeforebuy_vision.main:app'])]
        containers = [container('failed-rag', 'old-rag'),
                      container('created-api', 'old-api', service='api', status='created'),
                      container('running-vision', 'live-vision', service='vision', status='running')]
        self.assertEqual(cleanup_plan(images, containers, 'inspectbeforebuy'),
                         {'containers': ['created-api', 'failed-rag'], 'images': ['old-api', 'old-rag']})

    def test_other_project_or_manual_container_protects_shared_image(self):
        images = [image('old-rag', ['uvicorn', 'inspectbeforebuy_rag.main:app'])]
        for project in ('qandq-private-', 'another-project', ''):
            with self.subTest(project=project):
                containers = [container('ibb', 'old-rag'), container('other', 'old-rag', project=project)]
                self.assertEqual(cleanup_plan(images, containers, 'inspectbeforebuy'),
                                 {'containers': [], 'images': []})

    def test_app_identification_requires_exact_entrypoint(self):
        images = [image('old-app', ['streamlit', 'run', 'src/inspectbeforebuy_app/main.py']),
                  image('unrelated', ['streamlit', 'run', 'other_app.py']),
                  image('similar', ['uvicorn', 'inspectbeforebuy_rag_fake.main:app'])]
        self.assertEqual(cleanup_plan(images, [], 'inspectbeforebuy'),
                         {'containers': [], 'images': ['old-app']})


if __name__ == '__main__':
    unittest.main()
