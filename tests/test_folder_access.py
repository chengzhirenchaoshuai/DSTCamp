"""受控文件夹访问拦截的识别：只认「文档」里目录在却写不进的情况。"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _harness import run  # noqa: E402

from dstools.shared.folder_access import looks_blocked


def _error(winerror: int, filename: Path) -> OSError:
    # OSError(errno, strerror, filename, winerror)：Windows 上按 winerror 生成对应子类
    return OSError(0, "blocked", str(filename), winerror)


def test_looks_blocked() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        documents = Path(tmp) / "Documents"
        klei = documents / "Klei" / "DoNotStarveTogether"
        klei.mkdir(parents=True)
        # 2026-12-12 实例：父目录存在，建临时存档文件夹报 WinError 2
        assert looks_blocked(_error(2, klei / ".Cluster_1.d5d46535eff75737"), documents)
        assert looks_blocked(_error(5, klei / "Cluster_1"), documents)
        # 上级目录本来就不存在：真的是路径不对
        assert not looks_blocked(_error(3, klei / "missing" / "cluster.ini"), documents)
        # 不在「文档」里（受控文件夹访问默认不保护）
        assert not looks_blocked(_error(5, Path(tmp) / "other.txt"), documents)
        # 与「文档」同名前缀的兄弟目录不算在里面
        assert not looks_blocked(_error(5, Path(tmp) / "Documents2" / "x.txt"), documents)
        assert not looks_blocked(OSError(0, "x", str(klei / "a"), 32), documents)
        assert not looks_blocked(ValueError("x"), documents)
        assert not looks_blocked(None, documents)


run(globals())
