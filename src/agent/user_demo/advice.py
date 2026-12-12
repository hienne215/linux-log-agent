"""Deterministic, evidence-backed recommendations; never a model approval."""
import json
import os
import re
import stat
from .profile import ROOT,DemoFailure
from .collect import ev,safe
from .verification import recovery_passed


def read_error_log():
    """Bounded tail of this instance only. No journal/schema impersonation.

    This is a local application read, NOT an SDK tools/call. File identity,
    offset and mtime are retained; mtime is not claimed as each line's timestamp.
    """
    path=ROOT/'logs/error.log'
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        try:
            info=os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid()
                    or info.st_nlink!=1 or stat.S_IMODE(info.st_mode)&0o077):
                raise DemoFailure('UNSAFE_ERROR_LOG')
            start=max(0,info.st_size-8192)
            try:
                from .profile import private_read
                window=json.loads(private_read(ROOT/'run/log-window.json'))
                if window['inode']==info.st_ino and 0<=window['offset']<=info.st_size:start=max(start,window['offset'])
            except (OSError,ValueError,KeyError,TypeError):pass
            os.lseek(fd,start,os.SEEK_SET)
            raw=os.read(fd,min(info.st_size-start,8192))
            if start and not ('window' in locals() and start==window.get('offset')):raw=raw.split(b'\n',1)[-1]
            # Keep a compact tail, not a claim of exhaustive historical coverage.
            lines=raw.decode('utf-8',errors='strict').splitlines()[-6:]
            items=[]
            for line in lines:
                item=ev('nginx.error_log.v1',line[:1200])
                item['truncated']=len(line)>1200
                item['file_offset_start']=start
                item['file_inode']=info.st_ino
                item['file_mtime_ns']=info.st_mtime_ns
                items.append(item)
            return dict(tool='read_demo_error_log',status='partial',origin='application',
                source='private instance error log',evidence=items,
                data=dict(count=len(items),file='<demo>/logs/error.log',tail_bytes=len(raw),historical_coverage='not established'))
        finally:os.close(fd)
    except FileNotFoundError:
        return dict(tool='read_demo_error_log',status='error',error_code='NOT_FOUND',evidence=[],data=None)
    except (OSError,UnicodeError,DemoFailure):
        return dict(tool='read_demo_error_log',status='error',error_code='LOG_UNAVAILABLE',evidence=[],data=None)


def recommend(results,log=None):
    """Rules name only observed causes. Nothing here writes files or restarts."""
    config=results.get('check_config',{});service=results.get('service_status',{})
    health=results.get('verify_fix',{})
    checks=(health.get('data') or {}) if health.get('status') in ('ok','partial') else {}
    http_502=any(e['source'].endswith('http.loopback.v1') and 'status=502;' in e['excerpt']
                 for e in health.get('evidence',[]) if health.get('status') in ('ok','partial'))
    texts=[e['excerpt'] for r in (*results.values(),log or {}) for e in r.get('evidence',[])]
    joined='\n'.join(texts).lower()
    refs=list(dict.fromkeys(e['evidence_id'] for r in (*results.values(),log or {}) for e in r.get('evidence',[])))
    fresh_health=recovery_passed(results)
    data=config.get('data') or {};state=(service.get('data') or {}) if service.get('status')=='ok' else {}
    cause='insufficient';title='Chưa đủ bằng chứng';action='Đọc chi tiết bằng chứng; không suy đoán hoặc tự sửa.'
    if config.get('status')=='ok' and data.get('valid') is False:
        cause='configuration';title='Cấu hình Nginx có lỗi, không qua kiểm tra cú pháp.'
        action='Đối chiếu dòng lỗi và diff; bạn có thể đề xuất khôi phục bản tốt, rồi tự gõ mã để duyệt.'
    elif config.get('status')=='ok' and data.get('valid') is True:
        if 'address already in use' in joined and '127.0.0.1:8080' in joined and checks.get('overall_result')!='pass':
            cause='port_conflict';title='Log ghi nhận Nginx demo không sử dụng được cổng 8080 vì cổng bị chiếm.'
            action='Kiểm tra tiến trình giữ cổng; chỉ dừng tiến trình demo do bạn tạo. Rollback cấu hình không giải quyết cổng bị chiếm.'
        elif http_502 and 'connect() failed' in joined and 'upstream' in joined:
            cause='backend_unavailable';title='Nginx trả HTTP 502; log ghi không kết nối được backend.'
            action='Kiểm tra backend demo 127.0.0.1:8081. Không khẳng định lỗi cú pháp hoặc tự khởi động backend.'
        elif state.get('active_state') in ('inactive','failed') and not fresh_health:
            cause='service_stopped';title='Dịch vụ demo đang dừng hoặc khởi động thất bại; cấu hình hợp lệ.'
            action='Kiểm tra log trước khi bạn khởi động instance demo; không tự suy ra nguyên nhân dừng.'
        elif sum('[error]' in text.lower() for text in texts)>=3:
            cause='log_errors';title='Có nhiều dòng lỗi trong phần error log đọc được.'
            action='Đọc từng dòng log và URL liên quan; số dòng trong tail không phải tỷ lệ lỗi toàn hệ thống.'
            # open() without request context may be a missing include/config.
            # Only an actual HTTP request in the same line identifies a web file.
            if any(re.search(r'open\(\).*failed \(2: No such file or directory\).*request: "(?:GET|HEAD) /',text,re.I) for text in texts):
                title='Error log ghi nhận tệp web được yêu cầu không tồn tại; cấu hình qua nginx -t.'
                action='Đối chiếu URL và tệp nội dung được yêu cầu; chưa có bằng chứng phải khôi phục cấu hình.'
        elif fresh_health:
            cause='healthy';title='Nginx demo đang chạy; cấu hình hợp lệ và HTTP phản hồi tốt.'
            action='Chưa cần khôi phục. Kết quả chỉ áp dụng cho instance demo.'
    return dict(origin='application',label='Ứng dụng đề xuất (không phải AI)',cause=cause,
        summary=title,suggestion=action,evidence_ids=refs,executed=False)
