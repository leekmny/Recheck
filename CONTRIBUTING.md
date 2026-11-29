# Recheck 기여 안내

원본은 [leekmny/Recheck](https://github.com/leekmny/Recheck)이고 기본 브랜치는 `main`입니다. 작업 담당과 계약에 미치는 영향을 먼저 확인해 주세요. [담당 경계](OWNERSHIP.md) · [모듈 계약](CONTRACTS.md)

## Fork에서 작업하기

GitHub에서 원본을 본인 계정으로 fork한 뒤 아래 명령의 `YOUR_GITHUB_ID`를 본인 계정명으로 바꿉니다. `origin`은 본인의 fork, `upstream`은 원본을 가리켜야 합니다.

```sh
git clone https://github.com/YOUR_GITHUB_ID/Recheck.git
cd Recheck
git remote add upstream https://github.com/leekmny/Recheck.git
git remote -v
git fetch upstream
git switch -c feat/static-dsl upstream/main
```

동적 분석은 `feat/dynamic-runner`, 실험은 `test/independent-evaluation`, 통합은 `feat/integration-작업명`과 같이 목적이 드러나는 이름을 씁니다. 공통 계약을 바꿀 때는 현재 버전의 요청·응답 예시와 영향을 받는 모듈을 이슈나 초안 PR에 함께 적습니다.

## 개발 환경과 검증

Windows x64, Python 3.12, uv를 사용합니다. 저장소 루트에서 작업합니다.

```powershell
uv sync --locked --python 3.12
uv run --locked python -m pytest -q
uv run --locked python scripts/build_windows.py
```

변경 중에는 해당 테스트 파일만 지정해도 됩니다. PR을 보내기 전에는 전체 테스트를 실행하세요. Windows 배포에 영향을 주는 변경은 빌드 후 압축 해제된 GUI와 Worker까지 확인합니다. CI는 GitHub 호스팅 Windows에서 합성 자료만으로 테스트하고 ZIP의 EXE를 실행합니다. 연구 모델이나 실제 독립 평가를 검증했으면 사용한 환경과 범위를 PR에 별도로 기록합니다.

## 원본과 동기화하고 PR 보내기

작업 파일을 확인하고 관련 파일만 커밋한 뒤 아래와 같이 동기화합니다.

```sh
git status --short
git diff
git fetch upstream
git merge upstream/main
git push -u origin HEAD
```

충돌을 해결했다면 테스트를 다시 실행합니다. PR의 base는 `leekmny/Recheck:main`, head는 본인의 fork와 작업 브랜치로 지정합니다. 변경 목적, 검증 명령과 결과, fixture·실제 연동 구분을 템플릿에 채워 주세요. LKM이 담당자 검토와 필수 CI 결과를 확인한 뒤 병합합니다. [GitHub의 fork 안내](https://docs.github.com/en/pull-requests/how-tos/work-with-forks/fork-a-repo)

## 저장소 운영

원본 관리자는 `main` 보호 규칙에서 PR과 `windows-validation` 검사를 요구할 수 있습니다. 소유자가 유일한 검토자인 동안에는 독립된 승인 인원이나 CODEOWNER 승인을 필수 조건으로 설정하면 소유자 PR을 병합할 수 없습니다. 팀 인원과 권한에 맞춰 승인 수를 정합니다. CODEOWNERS는 검토자 지정에 사용합니다.

PR 검증에 제공자 키나 비공개 데이터를 전달하지 않습니다. 릴리스는 원본의 검토된 `main` 이력에 포함된 커밋에 관리자가 `v`로 시작하는 태그를 붙여 발행합니다. 릴리스 작업에서 만든 ZIP의 EXE를 검증하고 같은 ZIP·체크섬·빌드 정보를 업로드합니다. 태그를 발급할 수 있는 계정은 원본 저장소 관리자가 관리합니다. [GitHub Actions 보안 지침](https://docs.github.com/en/actions/reference/security/secure-use)
