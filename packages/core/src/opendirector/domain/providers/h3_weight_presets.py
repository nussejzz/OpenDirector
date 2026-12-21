import re

from opendirector.domain.input_rules import model_input_rules
from opendirector.domain.providers.h3_weights import adapter_family
from opendirector.domain.providers.model_connection import connection_fields

TURBO = re.compile(r'minimax_h3_(?P<task>fl2v|ref2v)_turbo_(?P<steps>\d+)step_v\d+\.\d+(?P<res>_768p)?(?:_bf16)?\.safetensors')
TURBO_8STEP_V12 = 'minimax_h3_fl2v_turbo_8step_v1.2_768p_bf16.safetensors'
PIKA = re.compile(r'pika_h3_flex_turbo_(?P<steps>\d+)step(?:_draft|_hd)?_(?P<task>fl2va|ref2va)(?P<lite>_lite_r\d+)?\.safetensors')
FLASHGEN_T2VA = 'minimax_h3_t2va_flashgen_4step_v1.0_768p_bf16.safetensors'
PAI = re.compile(r'minimax-h3-(?P<task>fl2va|ref2va)-acc-8step\.safetensors', re.IGNORECASE)


def _name(path):
    return path.replace('\\', '/').rstrip('/').rsplit('/', 1)[-1]


def _unit_scale(lora):
    return [{**lora[0], 'scale': 1.0}]


def _adapter(weights, name, family):
    partition, lora = weights.get('partition'), weights['lora']
    if family == 'pika_flex_turbo' and (match := PIKA.fullmatch(name)):
        warnings = ['pika_partition'] + ([] if match['lite'] else ['pika_buffer_rank'])
        return {'partition': match['task'], 'numInferenceSteps': int(match['steps']),
                'flowShift': 6.0 if match['task'] == 'fl2va' else 12.0, 'audioFlowShift': 3.0}, warnings
    if family == 'lightx2v_turbo':
        if '_comfyui' in name or not (match := TURBO.fullmatch(name)):
            return {}, ['turbo_diffusers_file']
        shift = 12.0 if name == TURBO_8STEP_V12 else 6.0 if match['res'] else 12.0
        prefill = {'numInferenceSteps': int(match['steps']), 'flowShift': shift, 'audioFlowShift': 3.0}
        warnings = ['turbo_lora_path', 'turbo_scale']
        if match['task'] == 'ref2v':
            prefill.update(partition='ref2va', tasks=['ref2va'])
            warnings.append('turbo_ref2v_partition')
        elif partition == 'ref2va' and name == TURBO_8STEP_V12:
            prefill['tasks'] = ['ref2va']
        else:
            prefill['tasks'] = ['t2va', 'fl2va']
            if partition == 'ref2va':
                warnings.append('turbo_fl2v_ref2va')
        return prefill, warnings
    if family == 'flashgen':
        if name == FLASHGEN_T2VA:
            return {'numInferenceSteps': 4, 'tasks': ['t2va'], **({} if partition else {'partition': 'fl2va'})}, [
                'flashgen_runtime', 'step_execution_steps']
        return {}, ['flashgen_runtime', 'flashgen_v2', 'step_execution_steps']
    if family == 'pai_acc' and (match := PAI.fullmatch(name)):
        return {'partition': match['task'].lower(), 'numInferenceSteps': 8, 'flowShift': 12.0, 'audioFlowShift': 3.0,
                'sampler': 'euler', 'lora': _unit_scale(lora)}, ['pai_limits']
    return {}, ['custom_unchecked']


def weight_preset(weights):
    weights = weights or {}
    lora = weights.get('lora') or []
    if not lora:
        fixed = weights.get('numInferenceSteps') is not None
        return {'preset': 'server_fixed' if fixed else 'base', 'prefill': {},
                'warnings': ['server_fixed_lora'] if fixed else []}
    name = _name(lora[0]['path'])
    family = adapter_family(lora[0]['path'])
    prefill, warnings = _adapter({**weights, 'lora': lora}, name, family)
    preset = 'custom' if warnings == ['custom_unchecked'] else family
    if weights.get('delivery') == 'server_merged' and family:
        warnings.append('merged_runtime_only')
    if weights.get('partition') and prefill.get('partition') not in {None, weights['partition']}:
        warnings.append('partition_mismatch')
    return {'preset': preset, 'prefill': prefill, 'warnings': warnings}


def connection_weight_preset(connection, weights):
    fields = connection_fields(connection['kind'], connection.get('connectionType', 'api'), connection.get('protocol'),
                               connection.get('authMode'), connection.get('proxyMode'))
    profile = model_input_rules({**connection, 'videoAdapter': connection.get('videoAdapter') or 'auto', **fields})['profile']
    preset = weight_preset(weights) if profile == 'vllm-omni-h3' else {'preset': None, 'prefill': {}, 'warnings': []}
    if profile == 'fasth3-omni' and any(adapter_family(item['path']) for item in (weights or {}).get('lora') or ()):
        preset['warnings'] = ['fasth3_family']
    return {'profile': profile, **preset}
