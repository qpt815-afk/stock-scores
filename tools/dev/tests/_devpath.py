# 시험이 tools/dev 를 import 경로에 넣는다(tools/dev 는 스크립트 폴더라 __init__.py 가 없다).
import sys, pathlib  # noqa: E401
_DEV = pathlib.Path(__file__).resolve().parents[1]
if str(_DEV) not in sys.path: sys.path.insert(0, str(_DEV))  # noqa: E701
