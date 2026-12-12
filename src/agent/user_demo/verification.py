"""Semantic checks for this application's two-check read-only health profile."""
from agent.anomaly import _time
from .collect import SOURCE
from .profile import UNIT

CHECK_SOURCES={'service_active':SOURCE+'systemctl.user.v1',
               'http_health':SOURCE+'http.loopback.v1'}


def validate_health(result):
    """Schema validation precedes this. References must support the requested check."""
    data=result['data'];checks=data['checks']
    names=[check['check_type'] for check in checks]
    if (len(names)!=2 or set(names)!=set(CHECK_SOURCES) or data['unit']!=UNIT
            or data['action_id'] is not None or data['baseline_evidence_refs']!=[]):
        raise ValueError('INVALID_HEALTH_PROFILE')
    evidence={item['evidence_id']:item for item in result['evidence']}
    verified=_time(data['verified_at'])
    if not _time(result['started_at'])<=verified<=_time(result['completed_at']):
        raise ValueError('INVALID_VERIFICATION_TIME')
    for check in checks:
        refs=check['evidence_refs']
        if not refs or len(refs)!=len(set(refs)):
            raise ValueError('MISSING_HEALTH_EVIDENCE')
        for ref in refs:
            item=evidence.get(ref)
            if (not item or item['source']!=CHECK_SOURCES[check['check_type']]
                    or item['unit']!=UNIT or not item['redacted'] or item['truncated']
                    or not _time(result['started_at'])<=_time(item['observed_at'])<=verified):
                raise ValueError('INVALID_HEALTH_EVIDENCE')
    values={check['result'] for check in checks}
    expected='fail' if 'fail' in values else 'unknown' if 'unknown' in values else 'pass'
    if data['overall_result']!=expected:raise ValueError('INCONSISTENT_HEALTH_RESULT')


def recovery_passed(results):
    """A completed write is separate from observed syntax/service/HTTP recovery."""
    try:
        config=results['check_config'];health=results['verify_fix']
        if (config['status']!='ok' or config['data']['valid'] is not True
                or health['status']!='ok'):return False
        validate_health(health)
        return health['data']['overall_result']=='pass'
    except (KeyError,TypeError,ValueError):return False
