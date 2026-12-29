'管理员账号运维(qt2调用): 查看用户名/重置密码/重置账号, 打印新明文'
import os
import secrets
import string
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # /app
from app.services import auth


def rand_pass(n=12):
    alphabet = string.ascii_letters + string.digits
    return ''.join(secrets.choice(alphabet) for _ in range(n))


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "show"
    if cmd == "show":
        print(f"管理员用户名: {auth.get_admin_username()}")
        print(f"密码已设置: {'是' if auth.is_configured() else '否'}")
        print("(密码为哈希存储, 无法查看明文; 用 reset-pass 重置)")
    elif cmd == "reset-pass":
        pw = sys.argv[2].strip() if len(sys.argv) > 2 else ""
        if len(pw) < 6:
            pw = rand_pass()   # 空或<6位 → 随机
        auth.set_password(pw)
        print("=" * 40)
        print("✅ 密码已重置")
        print(f"   用户名: {auth.get_admin_username()}")
        print(f"   新密码: {pw}")
        print("=" * 40)
    elif cmd == "reset-account":
        if len(sys.argv) < 3:
            print("用法: reset-account <用户名> [新密码]"); sys.exit(1)
        user = sys.argv[2]
        pw = sys.argv[3].strip() if len(sys.argv) > 3 else ""
        if len(pw) < 6:
            pw = rand_pass()   # 空或<6位 → 随机
        auth.set_admin_username(user)
        auth.set_password(pw)
        print("=" * 40)
        print("✅ 账号已重置")
        print(f"   用户名: {user}")
        print(f"   新密码: {pw}")
        print("=" * 40)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
