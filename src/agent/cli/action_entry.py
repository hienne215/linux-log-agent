"""Human-only CLI seam into the existing role-checked action controller.

Never called from model proposals or tool output. No shell, identity switch,
grant construction, implicit approval or retry. Controller owns TTY cleanup.
"""
import sys
import unicodedata


def wants_vm_demo(question, *, explicit=False):
    """Recognize only a direct human request for the fixed Nginx demo UI.

    This opens a menu, never creates approval or invokes execution. Exact
    normalized phrases avoid routing negation, other units or arbitrary text.
    """
    text = unicodedata.normalize("NFD", question.casefold().strip().replace("đ", "d"))
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    text = " ".join(text.rstrip(".?!").split())
    if explicit:
        return text in {"demo khoi dong lai nginx", "mo demo restart nginx"}
    return text in {"khoi dong lai nginx", "khoi dong lai nginx.service",
                    "restart nginx", "restart nginx.service",
                    "demo khoi dong lai nginx", "mo demo restart nginx"}

HELP = '''Hành động trong cùng chương trình linux-log-agent:
  linux-log-agent action demo                         (mở menu VM nhiều lượt)
  linux-log-agent action open-session                 (operator VM)
  linux-log-agent action propose SESSION_ID           (reader VM)
  linux-log-agent action review ACTION_ID              (operator xác nhận trực tiếp)
  linux-log-agent action status ACTION_ID
  linux-log-agent action execute ACTION_ID             (xác nhận thực thi riêng)
  linux-log-agent action execution-status ACTION_ID
  linux-log-agent action verify ACTION_ID --session SESSION_ID  (reader hậu kiểm)
Trong phiên hỏi đáp, dùng /action thay cho linux-log-agent action.
Chỉ VM được cấu hình và đúng vai trò; không tự bật quyền ghi trên laptop.
approved không có nghĩa executed; model không được cấp approval hoặc thực thi.
SESSION_ID/ACTION_ID là mã mới từ backend, không phải giá trị nhập nguyên văn.
'''

OPERATIONS = frozenset({'open-session', 'propose', 'review', 'status', 'execute',
                        'execution-status', 'verify'})


def main(argv):
    if not argv or argv == ['--help']:
        print(HELP, end='')
        return 0
    if argv == ['demo']:
        from agent.cli.lab_demo import main as demo_main
        return demo_main()
    if argv[0] not in OPERATIONS:
        print('Thao tác hành động không hợp lệ; dùng /action hoặc linux-log-agent action.', file=sys.stderr)
        return 2
    # Reuse the real controller: it validates IDs, OS identity and authenticated
    # sockets; review/execute retain separate fresh human TTY confirmations.
    from control_plane.command import main as control_main
    code = control_main(list(argv))
    if code:
        print('Hành động chưa hoàn tất. Cần VM, đúng vai trò và backend được cấu hình; không tự thử lại.', file=sys.stderr)
    return code
