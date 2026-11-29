# Recheck

Recheck는 모델이 만든 DSL 프로그램을 정적 검사와 공개 예시 실행에 연결하는 Windows 데스크톱 앱입니다. 실패한 후보의 진단을 다음 생성에 전달하고, 최종 후보와 그 근거를 별도 평가 환경으로 넘깁니다. 모든 시도와 중단 사유를 실행 이력에서 확인할 수 있습니다.

## Windows에서 실행하기

1. [Windows 배포 목록](https://github.com/leekmny/Recheck/releases)에서 `Recheck-windows-x64.zip`을 받습니다.
2. ZIP **전체**를 쓰기 가능한 임시 폴더 또는 원하는 설치 위치에 풉니다. `Recheck` 폴더 안에 `Recheck.exe`, `RecheckWorker.exe`, `_internal` 폴더가 함께 있어야 합니다.
3. `Recheck.exe`를 더블클릭합니다. 시작 화면의 **시연 실행**을 누르면 합성 문제의 후보 세 개가 차례로 정적 거절, 공개 오답, 공개 통과 판정을 받습니다. 기본 시연에는 별도 Python, GPU, 모델 서버가 필요하지 않습니다.
4. **이력 · 보고서**에서 실행을 선택하면 후보 원문과 판정, 수정 피드백을 볼 수 있습니다. 상세 기록에는 실제 요청과 응답이 담깁니다.

앱은 Windows 사용자별 앱 데이터 폴더에 SQLite DB와 학습 산출물을 저장합니다. 설정에서 다른 작업 공간을 선택하면 다음 실행부터 적용됩니다. 작업 공간마다 앱 한 개를 열 수 있습니다.

## 연구 작업 시작하기

| 화면 | 작업 |
| --- | --- |
| 데이터 | JSON/JSONL manifest를 가져와 선언된 분할, 공개 문제와 예시를 확인합니다. [합성 데이터 형식](examples/README.md) |
| 모델 · 학습 | 실행 중인 Ollama의 주소와 설치된 모델 ID를 입력하고 연결을 검사합니다. 외부 trainer를 사용할 때는 실행 파일, 버전, 데이터, 기본 모델과 설정을 지정한 뒤 학습을 시작합니다. [연동 방법](docs/ADAPTERS.md) |
| 설정 | 팀원이 제공한 정적·동적 모듈 등록 파일을 선택합니다. 제공자 키는 주소별로 Windows 자격 증명 관리자에 보관합니다. [모듈 계약](CONTRACTS.md) |
| 실행 | 문제와 모델, 생성 예산을 선택합니다. 사전 검사에서 제공자와 모듈을 확인합니다. 실행 중에는 단계와 로그를 볼 수 있고 작업을 취소할 수 있습니다. |
| 이력 · 보고서 | 두 실행을 선택해 비교하거나 기존 조건으로 새 실행을 시작합니다. 공개용 요약, 내부 근거 자료, 평가 인계 ZIP 중 용도에 맞는 파일을 내보냅니다. [평가 결과 연결](evaluation/README.md) |

시연은 합성 응답을 사용합니다. 실제 연구 실행에는 사용자 모델과 해당 DSL을 지원하는 두 모듈이 필요합니다. 외부 학습과 모델 다운로드는 자동으로 시작되지 않습니다. 훈련 결과를 추론에 쓰려면 제공자 모델과의 연결을 확인해야 합니다. 숨김 테스트와 독립 정답은 실험 담당자가 별도 환경에서 관리합니다.

## 담당 범위

| 담당자 | 산출물 |
| --- | --- |
| LKM | 데이터 등록, 모델·trainer 연동, 실행·수정 반복, 기록, Windows GUI·배포 |
| 임채령 | DSL 버전·문법, 파서와 정적 진단 |
| 신능일 | DSL 실행기, 격리, 자원 제한, 공개 출력 비교 |
| 최정우 | 데이터 분할, 독립 정답·숨김 테스트, 실험·분석과 집계 결과 |

모듈 변경은 각자 fork에서 개발한 뒤 원본 `main`에 PR을 보냅니다. [담당 경계](OWNERSHIP.md) · [팀원별 인계](TEAM_HANDOFF.md) · [기여 절차](CONTRIBUTING.md)

## 개발 및 빌드

Windows x64에서 Python 3.12와 uv를 사용합니다. 의존성 버전과 배포 파일 해시는 `uv.lock`에 고정했습니다. 저장소 루트의 PowerShell에서 실행하세요.

```powershell
uv sync --locked --python 3.12
$env:PYTHONPATH = (Resolve-Path src).Path
uv run --locked python -m recheck
uv run --locked python -m pytest -q
uv run --locked python scripts/build_windows.py
```

빌드 스크립트는 PyInstaller onedir에 GUI·Worker와 Qt 플랫폼 플러그인, 스키마, 시연 데이터를 담습니다. ZIP을 새 경로에 풀어 기본 Windows Qt로 실행한 뒤 `release/Recheck-windows-x64.zip`, `release/SHA256SUMS`, `release/build-info.json`을 생성합니다. `dist/<빌드 시각>/Recheck/`에는 압축 전 배포 폴더가 있습니다.

[실행 구조](ARCHITECTURE.md) · [재현성](REPRODUCIBILITY.md) · [검증 결과와 수동 점검 절차](VALIDATION.md)
