"""Bounded, question-aware display of validated facts; never tool routing.

Keep the canonical ledger intact. Free log/model text is not a trusted answer.
"""
from collections import Counter
import math
import re
import unicodedata

from agent.service_binding import inode_snapshot, memory_snapshot
from agent.diagnostics.service_snapshot import parse_snapshot
from agent.diagnostics.journal_policy import marker_counts, parse_stamp

_NAMES = {'service_status':'Dịch vụ', 'disk_usage':'Ổ đĩa /',
          'list_failed_units':'Dịch vụ lỗi', 'listening_ports':'Cổng mạng',
          'query_journal':'Journal Nginx', 'search_log':'Log Nginx',
          'detect_anomaly':'Bất thường Nginx', 'verify_fix':'Hậu kiểm Nginx',
          'memory_oom_events':'RAM/OOM', 'failed_logins':'Đăng nhập thất bại',
          'check_config':'Cấu hình Nginx', 'restart_service':'Đề xuất restart'}
_ERRORS = {'PERMISSION_DENIED':'không đủ quyền để kiểm tra.',
           'NOT_FOUND':'không tìm thấy dịch vụ hoặc nguồn dữ liệu.',
           'UNSUPPORTED':'môi trường chưa hỗ trợ phép kiểm tra này.',
           'OUTPUT_LIMIT':'dữ liệu vượt giới hạn; chưa có kết quả đầy đủ.',
           'TIMEOUT':'hết thời gian chờ; kết quả chưa xác định.',
           'EXECUTION_UNKNOWN':'kết quả thực thi chưa xác định.',
           'POLICY_DENIED':'yêu cầu nằm ngoài phạm vi được phép.'}
_STATES = {'budget_exhausted':'Hết thời gian hoặc lượt kiểm tra; chưa có kết luận đầy đủ.',
           'cancelled':'Đã hủy yêu cầu.', 'tool_timeout':'Hết thời gian chờ công cụ.',
           'disconnected':'Mất kết nối với công cụ.',
           'policy_denied':'Yêu cầu nằm ngoài phạm vi được phép.',
           'data_policy':'Không thể sử dụng dữ liệu nhận được một cách an toàn.',
           'invalid_evidence':'Bằng chứng không hợp lệ; không đưa ra kết luận.',
           'invalid_arguments':'AI đề xuất đối số không hợp lệ; đã dừng.',
           'invalid_decision':'Không nhận được đề xuất hợp lệ từ AI.',
           'insufficient_evidence':'Chưa đủ bằng chứng để kết luận.',
           'tool_error':'Chưa hoàn tất kiểm tra; dùng --verbose để xem chi tiết.',
           'output_limit':'Kết quả vượt giới hạn; chưa có kết luận đầy đủ.',
           'cleanup_pending':'Chưa xác nhận đóng hết tài nguyên; vui lòng chờ.',
           'repeated_call':'Đã dừng vì công cụ bị đề xuất lặp lại.'}
_SOURCE = {'collector.service_status.systemctl.v1':'systemd (service_status)',
           'collector.disk_usage.statvfs.v1':'statvfs (filesystem)',
           'collector.list_failed_units.systemctl.v1':'systemd (failed units)',
           'collector.listening_ports.ss.v1':'ss (socket snapshot)',
           'collector.query_journal.journalctl.v1':'journal Nginx',
           'collector.search_log.nginx_journal.v1':'journal Nginx',
           'collector.search_log.nginx_error.v1':'error log Nginx',
           'collector.verify_fix.loopback_http.v1':'HTTP loopback',
           'collector.verify_fix.journalctl.v1':'journal hậu kiểm',
           'collector.memory_oom_events.meminfo.v1':'meminfo',
           'collector.memory_oom_events.journal.kernel.v1':'kernel journal',
           'collector.failed_logins.journal.auth.v1':'authentication journal',
           'collector.failed_logins.auth.log.v1':'auth.log',
           'collector.failed_logins.coverage.v1':'độ phủ authentication',
           'collector.check_config.nginx.v1':'nginx -t trong sandbox'}
# Display preferences only: these patterns never select or authorize a tool.
_REQUESTS = {
    'detail':r'\b(?:chi tiet|cu the|day du|toan bo|liet ke|danh sach|details|list all)\b',
    'source':r'\b(?:nguon|source|provenance)\b',
    'time':r'\b(?:thoi diem|luc nao|khi nao|timestamp|observed_at)\b',
    'evidence':r'\b(?:bang chung|evidence|citation)\b',
    'owner':r'\b(?:tien trinh|process|pid|chu so huu|ai dang)\b',
    'address':r'\b(?:dia chi|address|interface|bind|ip)\b',
    'cause':r'\b(?:tai sao|vi sao|nguyen nhan|why|root cause)\b',
    'http':r'\b(?:website|web|http|https|health|truy cap duoc|khoe)\b',
    'external':r'\b(?:internet|ben ngoai|tu xa|ten mien|domain)\b',
    'disk':r'\b(?:o dia|dung luong|disk|filesystem|inode)\b',
    'ram':r'\b(?:ram|bo nho|memory|oom)\b',
    'ports':r'\b(?:port|cong (?:tcp|udp|80|22|53)|socket)\b',
    'config':r'\b(?:cu phap|cau hinh|nginx -t|check_config)\b',
    'auth':r'\b(?:dang nhap|xac thuc|failed_logins|authentication)\b',
    'logs':r'\b(?:journal|log|nhat ky)\b',
    'anomaly':r'\b(?:bat thuong|anomaly|tan suat loi)\b',
    'inode':r'\binode(?:s)?\b',
    'capacity':r'\b(?:tong dung luong|dung luong tong|total capacity|total size)\b',
    'identity':r'\b(?:danh tinh|ten nguoi dung|user nao|ip|dia chi nguon)\b',
}


def _needs(question):
    if type(question) is not str:
        return set()
    text = unicodedata.normalize('NFKC', question).casefold()
    text = ''.join(c for c in unicodedata.normalize('NFD', text)
                   if not unicodedata.combining(c)).replace('đ', 'd')
    return {key for key, pattern in _REQUESTS.items() if re.search(pattern, text)}


def _number(value):
    if type(value) not in (int,float) or not math.isfinite(value) or value < 0:
        raise ValueError()
    return value


def _count(value):
    if type(value) is not int or not 0 <= value <= 2**63:
        raise ValueError()
    return value


def _utc(value):
    return parse_stamp(value).strftime('%Y-%m-%d %H:%M:%S UTC')


def _coverage(data):
    names={'journal.kernel':'kernel journal', 'dmesg':'dmesg',
           'journal.auth':'authentication journal', 'auth.log':'auth.log'}
    states={'ok':'đọc được', 'permission_denied':'không đủ quyền', 'unavailable':'không khả dụng'}
    return ['Nguồn '+names[c['source']]+': '+states[c['status']]+'.'
            for c in data.get('coverage',[])]


def _logs(name, data, needs):
    count=_count(data['count']);records=data['entries' if name=='query_journal' else 'matches']
    if count!=len(records):
        raise ValueError()
    lines=[_NAMES[name]+': thấy '+str(count)+' bản ghi phù hợp trong nguồn đọc được.']
    markers=marker_counts(records)  # Accept only fixed redacted marker labels.
    labels={'error':'error', 'failed':'failed', 'permission denied':'permission denied',
            'address already in use':'address already in use (địa chỉ/cổng đang được dùng)'}
    selected=[labels[key]+': '+str(value) for key,value in markers.items() if value]
    if selected:
        lines.append('Nhãn trong log: '+'; '.join(selected)+'.')
    elif count:
        lines.append('Có bản ghi phù hợp, nhưng chưa có nhãn lỗi cụ thể để diễn giải.')
    if 'detail' in needs or 'cause' in needs:
        lines.append('Nội dung log gốc được giữ kín; nhãn lỗi không tự xác nhận nguyên nhân.')
    if 'time' in needs or 'detail' in needs:
        times=[_utc(record['timestamp']) for record in records]
        if times:lines.append('Bản ghi nhìn thấy (UTC): '+min(times)+' → '+max(times)+'.')
    return lines


def _verification(result):
    data=result['data'];evidence={e['evidence_id']:e for e in result.get('evidence',[])}
    labels={'service_active':'Trạng thái Nginx', 'http_health':'HTTP loopback',
            'no_new_failures':'Lỗi journal mới', 'port_listening':'Cổng lắng nghe'}
    states={'pass':'đạt phép kiểm tra', 'fail':'không đạt', 'unknown':'chưa xác minh đầy đủ'}
    lines=[]
    for check in data['checks']:
        kind=check['check_type'];outcome=check['result']
        line=labels[kind]+': '+states[outcome]+'.'
        if kind=='http_health':
            for ref in check.get('evidence_refs',[]):
                item=evidence[ref]
                if item['source']!='collector.verify_fix.loopback_http.v1':raise ValueError()
                match=re.fullmatch(r'Loopback HEAD / returned HTTP ([1-5][0-9]{2}); fixed 127\.0\.0\.1:80; no redirect followed; no body retained',item['excerpt'])
                if match is None:raise ValueError()
                code=int(match[1]);expected='pass' if 200<=code<300 else 'fail' if code>=400 else 'unknown'
                if outcome!=expected:raise ValueError()
                line+=' HTTP '+str(code)+' tại 127.0.0.1:80.'
            if check.get('summary')=='Loopback HTTP connection refused; no HTTP response received.':
                line+=' Kết nối bị từ chối; chưa nhận phản hồi HTTP.'
            elif not check.get('evidence_refs') and outcome=='unknown':
                line+=' Chưa nhận phản hồi HTTP hợp lệ (có thể timeout).'
        if kind=='no_new_failures' and outcome=='unknown':
            line+=' Chưa đủ độ phủ journal để xác nhận không có lỗi mới.'
        lines.append(line)
    return lines


def _anomaly(result):
    data=result['data'];lines=[]
    if data['insufficient_signals']:
        lines.append('Chưa đủ dữ liệu nền để đánh giá bất thường Nginx.')
    elif data['anomalies']:
        lines.append('Có dấu hiệu tăng lỗi theo quy tắc local; chưa xác định nguyên nhân.')
    else:
        lines.append('Chưa thấy mức tăng chạm ngưỡng trên các bản ghi đọc được.')
    items=result.get('evidence',[])
    if items:
        first=items[0]['excerpt'].split('\n',1)[0]
        baseline=re.search(r'; baseline_visible_count=([0-9]+);',first)
        current=re.search(r'; current_visible_count=([0-9]+);',first)
        if baseline and current:
            b,c=_count(int(baseline[1])),_count(int(current[1]))
            if b+c!=len(items):raise ValueError()
            lines.append('Hai cửa sổ 15 phút: trước '+str(b)+', sau '+str(c)+' bản ghi lỗi nhìn thấy.')
    if data['anomalies']:
        lines.append('Ngưỡng local chưa hiệu chuẩn; không phải kết luận thống kê hoặc nguyên nhân lỗi.')
    return lines


def _result(name, result, needs):
    status=result.get('status')
    if status=='error':
        lines=[_NAMES[name]+': '+_ERRORS.get(result.get('error_code'),'chưa có kết quả hợp lệ.')]
        if name=='check_config' and result.get('error_code') in ('PERMISSION_DENIED','UNSUPPORTED'):
            lines.append('Chưa kiểm tra được cú pháp; không kết luận cấu hình đúng hay sai.')
        return lines
    if status not in ('ok','partial','approval_required'):
        return [_NAMES[name]+': chưa có kết quả hợp lệ.']
    data=result['data']
    if name=='service_status':
        label={'nginx.service':'Nginx','ssh.service':'SSH','cron.service':'Cron'}[data['unit']]
        state=data['active_state'];sub=data['sub_state']
        if data['load_state']=='not-found':return [label+': không tìm thấy dịch vụ.']
        if (data['load_state'],state,sub)==('loaded','active','running'):lines=[label+' đang chạy.']
        elif state=='failed':lines=[label+' đang ở trạng thái lỗi (failed).']
        elif state=='inactive':lines=[label+' hiện không hoạt động.']
        else:lines=[label+': chưa xác nhận dịch vụ đang chạy ổn định.']
        if 'detail' in needs:
            # Do not echo arbitrary systemd/peer strings into the terminal.
            if any(re.fullmatch(r'[a-z-]{1,32}',data[k]) is None for k in ('load_state','active_state','sub_state')):raise ValueError()
            lines.append('Systemd: load='+data['load_state']+'; active='+state+'; sub='+sub+'.')
        return lines
    if name=='disk_usage':
        used=_number(data['used_percent']);available=_number(data['available_bytes'])/1024**3
        if used>100:raise ValueError()
        lines=[f'Ổ đĩa /: đã dùng {used:.1f}%, còn khả dụng {available:.2f} GiB.']
        inodes=inode_snapshot(result)
        if inodes is not None:
            line='Inode còn khả dụng: '+str(_count(inodes['available']))
            if 'detail' in needs or 'disk' in needs:
                line+=' / '+str(_count(inodes['total']))
                if inodes['used_percent'] is not None:line+=f"; đã dùng {_number(inodes['used_percent']):.1f}%"
            lines.append(line+'.')
        elif 'disk' in needs and 'inode' in needs:
            lines.append('Chưa có số liệu inode.')
        if 'capacity' in needs:lines.append('Response hiện có không cung cấp tổng dung lượng; không suy ngược từ phần trăm.')
        return lines
    if name=='list_failed_units':
        count=_count(data['count']);rows=data['failed_units']
        if count!=len(rows):raise ValueError()
        limit=6 if 'detail' in needs else 3
        names=[r['unit'] for r in rows[:limit]
               if type(r.get('unit')) is str and re.fullmatch(r'[A-Za-z0-9_.@:-]{1,64}',r['unit'])]
        if len(names)!=min(count,limit):raise ValueError()
        lines=[f'Có {count} unit failed trong dữ liệu đọc được.'+(' '+', '.join(names[:3]) if names else '')]
        if len(names)>3:lines.append('Unit failed tiếp: '+', '.join(names[3:])+'.')
        if count>len(names):lines.append(f'Đang hiện {len(names)}/{count} unit failed; dùng --verbose để xem phần còn lại.')
        return lines
    if name=='listening_ports':
        count=_count(data['count']);ports=data['ports']
        if count!=len(ports):raise ValueError()
        cap=8 if 'detail' in needs else 5
        rows=[]
        for row in ports[:cap]:
            protocol={'tcp':'TCP','udp':'UDP'}[row['protocol']];port=_count(row['port'])
            if not 1<=port<=65535:raise ValueError()
            text=protocol+' '+str(port)
            if 'address' in needs:
                address={'0.0.0.0':'mọi IPv4','::':'mọi IPv6','127.0.0.1':'loopback IPv4',
                         '::1':'loopback IPv6','*':'mọi địa chỉ','[REDACTED]':'địa chỉ đã ẩn'}[row['address']]
                text+=' ('+address+')'
            rows.append(text)
        lines=[f'Thấy {count} socket lắng nghe'+(': '+', '.join(rows) if rows else '')+'.']
        if count>len(rows):lines.append(f'Đang hiện {len(rows)}/{count} socket; dùng --verbose để xem phần còn lại.')
        if 'owner' in needs:lines.append('Phép kiểm tra này không cung cấp tiến trình sở hữu cổng; không suy đoán từ số cổng.')
        return lines
    if name in ('query_journal','search_log'):
        return _logs(name,data,needs)
    if name=='memory_oom_events':
        ram=memory_snapshot(result);count=_count(data['count'])
        available=_number(ram['MemAvailable'])/1024**3;total=_number(ram['MemTotal'])/1024**3
        lines=[f'RAM khả dụng: {available:.2f}/{total:.2f} GiB.',f'OOM: {count} sự kiện trong dữ liệu đọc được.']
        if 'owner' in needs or 'detail' in needs:
            from agent.diagnostics.system_diagnostics import KNOWN_PROCESSES
            for event in data['events'][:3]:
                process=event['process']
                label=(process if process in KNOWN_PROCESSES else 'tiến trình đã ẩn danh'
                       if type(process) is str and re.fullmatch(r'process-[a-f0-9]{24}',process) else 'chưa xác định tiến trình')
                lines.append('OOM '+_utc(event['timestamp'])+': '+label+'.')
            if count>3:lines.append('Chỉ hiện 3 sự kiện OOM; dùng --verbose để xem thêm.')
        return lines+_coverage(data)
    if name=='failed_logins':
        count=_count(data['count']);events=data.get('events',[])
        lines=[f'Thấy {count} sự kiện xác thực thất bại trong nguồn đọc được.']
        if events:
            counts=Counter({'sshd':'SSH','sudo':'sudo','login':'login','su':'su'}[e['service']] for e in events)
            lines.append('Theo dịch vụ: '+', '.join(k+' '+str(v) for k,v in sorted(counts.items()))+'.')
        if 'identity' in needs:lines.append('Danh tính và IP gốc đã được ẩn; không xác định người hoặc địa chỉ thật.')
        return lines+_coverage(data)
    if name=='check_config':
        if type(data['valid']) is not bool:raise ValueError()
        lines=['Cú pháp Nginx: '+('hợp lệ.' if data['valid'] else 'không hợp lệ.')]
        if not data['valid']:
            issues=data.get('issues',[])
            counts=Counter({'info':'thông tin','warning':'cảnh báo','error':'lỗi'}[x['severity']] for x in issues)
            if counts:lines.append('Vấn đề cấu hình: '+', '.join(str(v)+' '+k for k,v in sorted(counts.items()))+'.')
            lines.append('Thông báo và đường dẫn cấu hình gốc được giữ kín; không tự sửa hoặc reload.')
        return lines
    if name=='detect_anomaly':return _anomaly(result)
    if name=='verify_fix':return _verification(result)
    if name=='restart_service':
        action=data['action_id']
        if type(action) is not str or not re.fullmatch('[0-9a-f]{32}',action):raise ValueError()
        state={'pending':'chờ người dùng duyệt','approved':'đã duyệt đề xuất',
               'rejected':'đã từ chối','expired':'đã hết hạn'}.get(data['proposal_status'],'chưa xác định')
        outcome={None:'Thực thi chưa xác định.',True:'Job hoàn tất; chưa có nghĩa đã sửa lỗi.',False:'Chưa thực hiện restart.'}
        executed=data['executed']
        if executed is not None and type(executed) is not bool:raise ValueError()
        return ['Đề xuất restart Nginx: '+state+'.','Action ID: '+action,outcome[executed]]
    return []
def _service_details(result, question):
    """Select display fields only. Never route tools or echo the user's text."""
    if type(question) is not str:
        return []
    text = unicodedata.normalize('NFKC', question).casefold()
    # Accent-insensitive display preferences; authorization/dispatch stay with AI
    # and the existing canonical binding, regardless of these matches.
    text = ''.join(c for c in unicodedata.normalize('NFD', text)
                   if not unicodedata.combining(c)).replace('đ', 'd')
    exit_requested = re.search(r'\b(?:ma thoat|exit(?:[ _-]+(?:code|status))?|exec_main_(?:code|status)|signal|tin hieu)\b', text)
    restart_requested = re.search(r'\b(?:restart_count|nrestarts|so (?:lan )?(?:tu dong )?(?:restart|khoi dong lai))\b', text)
    if not (exit_requested or restart_requested):
        return []
    details = None
    try:
        rows = [e for e in result['evidence']
                if e.get('source') == 'collector.service_status.systemctl.v1']
        if len(rows) != 1:
            raise ValueError()
        data, details = parse_snapshot(rows[0]['excerpt'], result['data']['unit'])
        if any(data[k] != result['data'][k] for k in data):
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        details = None
    lines = []
    if exit_requested:
        code = details['exec_main_code'] if details else None
        status = details['exec_main_status'] if details else None
        if code == 1 and status is not None:
            lines.append('Mã thoát lần kết thúc gần nhất: '+str(status)+'.')
        elif code in (2, 3) and status is not None:
            lines.append('Lần kết thúc gần nhất: signal '+str(status)+'; không phải mã thoát thông thường.')
        else:
            lines.append('Mã thoát gần nhất: chưa có lần kết thúc được systemd xác nhận.')
    if restart_requested:
        count = details['restart_count'] if details else None
        lines.append('Số lần tự động restart do systemd ghi nhận: '+str(count)+'.'
                     if count is not None else 'Số lần tự động restart: systemd chưa cung cấp dữ liệu.')
    return lines


def _metadata(name, result, needs):
    items=result.get('evidence',[]);lines=[]
    if not items:
        if needs & {'evidence','source','time'}:
            lines.append(_NAMES[name]+': chưa có evidence để cung cấp nguồn/thời điểm.')
        return lines
    if 'source' in needs:
        origins=[]
        for item in items:
            value=item['source']
            label=_SOURCE.get(value,'nguồn synthetic/fixture' if type(value) is str and value.startswith(('synthetic','fixture','mock')) else 'nguồn chưa nhận diện')
            if label not in origins:origins.append(label)
        lines.append('Nguồn '+_NAMES[name]+': '+', '.join(origins[:3])+'.')
    if 'time' in needs:
        times=[_utc(e['observed_at']) for e in items]
        lines.append('Ghi nhận '+_NAMES[name]+': '+(times[0] if min(times)==max(times) else min(times)+' → '+max(times))+'.')
    if 'evidence' in needs:
        for item in items[:2]:
            ref=item['evidence_id']
            if type(ref) is not str or re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}',ref) is None:raise ValueError()
            lines.append('Evidence '+_NAMES[name]+': '+ref)
        if len(items)>2:lines.append('Chỉ hiện 2/'+str(len(items))+' evidence IDs; ledger đầy đủ trong report.')
    return lines


def _missing(results, needs):
    """Disclose missing requested checks; never substitute a tool or invent data."""
    lines=[]
    checks=results.get('verify_fix',{}).get('data',{}).get('checks',[])
    http_checked=any(c.get('check_type')=='http_health' for c in checks)
    if 'http' in needs and not http_checked:
        lines.append('Chưa có kết quả HTTP; trạng thái service hoặc cổng mở chưa chứng minh website hoạt động.')
    if 'external' in needs:
        lines.append('Chưa kiểm tra truy cập từ Internet/tên miền; HTTP loopback chỉ phản ánh máy này.')
    expected={'disk':('disk_usage',),'ram':('memory_oom_events',),'ports':('listening_ports',),
              'config':('check_config',),'auth':('failed_logins',),'logs':('query_journal','search_log'),
              'anomaly':('detect_anomaly',)}
    missing=[_NAMES[names[0]] for flag,names in expected.items()
             if flag in needs and not any(name in results for name in names)
             and not (flag=='logs' and any(c.get('check_type')=='no_new_failures' for c in checks))]
    if missing:lines.append('Chưa có kết quả cho phần đã hỏi: '+', '.join(missing)+'.')
    if 'cause' in needs and results:
        lines.append('Các dấu hiệu trên chưa đủ xác nhận nguyên nhân lỗi; không thực hiện sửa lỗi.')
    return lines


def _bounded(groups, warnings, critical):
    """Share the display budget: each tool gets a summary before any extras."""
    warnings=list(dict.fromkeys(warnings));critical=list(dict.fromkeys(critical))
    remaining=16-len(warnings)-len(critical)
    shown=[[g[0]] for g in groups if g]
    extras=[g[1:] for g in groups if g]
    available=max(0,remaining-len(shown))
    omitted=False
    # Reserve one line for an explicit omission notice whenever needed.
    total_extra=sum(map(len,extras))
    if total_extra>available:
        available=max(0,available-1);omitted=True
    for offset in range(max(map(len,extras),default=0)):
        for index,rows in enumerate(extras):
            if offset<len(rows) and available:
                shown[index].append(rows[offset]);available-=1
    lines=[line for group in shown for line in group]
    if omitted:lines.append('Còn chi tiết đã lược; dùng --verbose hoặc report để xem đầy đủ.')
    lines=lines[:max(0,16-len(warnings)-len(critical))]+warnings+critical
    # Every generated line is fixed text plus bounded typed fields, never raw logs.
    # Keep a second byte-independent terminal bound, preserving all warnings.
    while len('\n'.join(lines))>3500 and len(lines)>len(warnings)+len(critical):
        lines.pop(len(lines)-len(warnings)-len(critical)-1)
    return '\n'.join(lines)+'\n'


def _limitation(name, result):
    """Explain each bounded source without upgrading partial or inventing coverage."""
    if result.get('truncated'):
        return 'Giới hạn '+_NAMES[name]+': dữ liệu bị cắt; chưa có kết quả đầy đủ.'
    if result.get('status') != 'partial':
        return None
    reason = {
        'query_journal': 'chỉ các bản ghi đọc được trong cửa sổ; chưa xác nhận đủ lịch sử/quyền.',
        'search_log': 'chỉ các kết quả khớp trong nguồn đọc được; không khẳng định toàn bộ log không có lỗi.',
        'memory_oom_events': 'RAM đã đọc; độ phủ lịch sử OOM chưa được xác nhận đầy đủ.',
        'failed_logins': 'chưa xác nhận đủ nguồn/lịch sử; số 0 không chứng minh không có đăng nhập lỗi.',
        'detect_anomaly': 'so sánh trong dữ liệu nhìn thấy; không xác nhận nguyên nhân hoặc độ phủ đầy đủ.',
        'verify_fix': 'các phép kiểm đã đọc được giữ riêng; chưa xác minh sửa lỗi thành công.',
    }.get(name, 'chỉ có một phần dữ liệu; chưa kết luận đầy đủ.')
    return 'Giới hạn '+_NAMES[name]+': '+reason


def format_brief(report, results, *, question=''):
    """Question-aware facts only; keep errors, unknown and cleanup visible."""
    needs=_needs(question);groups=[];partial=False
    warnings=[_STATES[report.status]] if report.status in _STATES else []
    for name,result in results.items():
        if name not in _NAMES or type(result) is not dict:continue
        try:
            lines=_result(name,result,needs)
            if name=='service_status' and result.get('status') in ('ok','partial'):
                lines+=_service_details(result,question)
            lines+=_metadata(name,result,needs)
            note = _limitation(name, result)
            if note:
                warnings.append(note)
                partial = True
        except (KeyError,TypeError,ValueError,IndexError,OverflowError):
            lines=[_NAMES[name]+': chưa có dữ liệu hợp lệ để hiển thị.']
        groups.append(lines)
    if not groups:groups=[['Chưa có dữ liệu quan sát để hiển thị.']]
    if report.status!='observing':
        try:warnings+=_missing(results,needs)
        except (KeyError,TypeError,ValueError):pass  # Tool-level invalid-data notice already retained.
    if report.status=='limited' and not partial:
        warnings.append('Chưa đủ dữ liệu để hoàn tất toàn bộ yêu cầu.')
    if (report.status=='tool_error' and report.execution_state=='response_received'
            and any(r.get('status')=='error' for r in results.values() if type(r) is dict)):
        warnings=[w for w in warnings if w != _STATES['tool_error']]
    critical=[]
    if report.execution_state=='unknown':critical.append('Kết quả lần gọi chưa xác định; không tự thử lại.')
    if report.cleanup_pending:critical.append('Chưa đóng hết tài nguyên; không gửi lại yêu cầu.')
    return _bounded(groups,warnings,critical)
