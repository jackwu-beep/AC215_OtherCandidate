"""Compile the verified data -> managed training -> locked evaluation graph."""
from kfp import compiler, dsl
from google_cloud_pipeline_components.v1.custom_job import create_custom_training_job_from_component
import re


def compile_pipeline(image, config, output):
    if not re.fullmatch(r'[a-z0-9./_-]+@sha256:[a-f0-9]{64}', image):
        raise ValueError('training image must be pinned by digest')

    @dsl.container_component
    def prepare(input_descriptor: str, run_id: str, prefix: str, prepared: dsl.Output[dsl.Artifact]):
        return dsl.ContainerSpec(image=image, command=['python', '-m', 'inspectbeforebuy_vision.vertex_workflow'],
            args=['prepare', '--input', input_descriptor, '--output', prepared.path,
                  '--run-id', run_id, '--prefix', prefix])

    @dsl.container_component
    def train(prepared: dsl.Input[dsl.Artifact], run_id: str, prefix: str, model: dsl.Output[dsl.Artifact]):
        return dsl.ContainerSpec(image=image, command=['python', '-m', 'inspectbeforebuy_vision.vertex_workflow'],
            args=['train', '--input', prepared.path, '--output', model.path,
                  '--run-id', run_id, '--prefix', prefix])

    @dsl.container_component
    def evaluate(model: dsl.Input[dsl.Artifact], run_id: str, prefix: str, evaluation: dsl.Output[dsl.Artifact]):
        return dsl.ContainerSpec(image=image, command=['python', '-m', 'inspectbeforebuy_vision.vertex_workflow'],
            args=['evaluate', '--input', model.path, '--output', evaluation.path,
                  '--run-id', run_id, '--prefix', prefix])

    managed_train = create_custom_training_job_from_component(
        train, display_name='ibb-vision-layer4-training', machine_type=config['machine_type'],
        replica_count=1, boot_disk_size_gb=100, timeout=config['training_timeout'],
        service_account=config['training_account'], restart_job_on_worker_restart=False)

    @dsl.pipeline(name='ibb-vision-reproduction')
    def workflow(input_descriptor: str, run_id: str, prefix: str):
        prepared = prepare(input_descriptor=input_descriptor, run_id=run_id, prefix=prefix)
        prepared.set_cpu_limit('4').set_memory_limit('15Gi').set_caching_options(False)
        trained = managed_train(prepared=prepared.outputs['prepared'], run_id=run_id, prefix=prefix)
        trained.set_caching_options(False)
        evaluated = evaluate(model=trained.outputs['model'], run_id=run_id, prefix=prefix)
        evaluated.set_cpu_limit('4').set_memory_limit('15Gi').set_caching_options(False)

    compiler.Compiler().compile(workflow, package_path=str(output))
