# Windows 검증 기록

2026-11-30에 Windows 11 Pro x64 (빌드 26200), CPython 3.12.10, uv 0.13.8에서 실행했습니다. 배포본의 정확한 커밋, 패키지 버전과 파일별 SHA-256은 해당 빌드의 `build-info.json`과 `SHA256SUMS`에 기록됩니다.

전체 소스 테스트 결과는 `68 passed, 4 subtests passed`입니다. 공개 통과 판정과 최종 후보 확정 사이에 기한이 끝나는 경우도 확인했습니다. 통과로 기록된 완료 실행에는 해당 후보의 ID와 해시가 함께 남습니다.

| 범위 | 수행한 검사와 관찰 결과 |
| --- | --- |
| 데이터·저장 | JSON/JSONL 등록, 분할 사이의 중복, 실패한 트랜잭션, 체크포인트·실행 파일 변경, 중단 후 복구를 검사했습니다. 중복·변경이 있는 입력을 거절했습니다. |
| 합성 파이프라인 | 정적 거절 → 공개 오답 → 공개 통과 시연에서 후보 3개와 부모 관계를 보존하고 세 번째 후보를 확정했습니다. 공개 예시가 비어 있거나 결과가 누락·중복되면 통과하지 않았습니다. |
| 모듈 통신 | 합성 외부 프로세스를 호출했습니다. 다른 후보·요청·실행·어댑터의 응답, 잘못된 요청 해시 및 산출물 경로를 거절했습니다. |
| 수명 관리 | 실제 장기 실행 helper와 자식 프로세스로 준비 지연, 출력 폭주, 취소, 시간 초과, 정상 종료와 소유 프로세스 강제 종료를 검사했습니다. |
| 모델 | 모의 HTTP 서버로 응답 스키마, 오류, digest 변경을 검사했습니다. 별도로 이 PC의 기존 Ollama 모델에 합성 입력을 보내 실제 후보 텍스트를 받았습니다. 아래 표에 호출 조건을 기록했습니다. |
| 학습 | Qt의 학습 시작 버튼으로 Worker와 외부 합성 trainer를 실행했습니다. train/dev 전용 입력, 로그, 취소와 체크포인트 등록을 확인했습니다. 생성한 합성 체크포인트의 추론 상태는 BLOCKED였습니다. |
| 독립 평가 인터페이스 | 최종 후보 원본과 실행 manifest를 ZIP으로 내보내고 일치하는 합성 집계를 연결했습니다. 다른 요청 문맥과 임의 상세 필드를 거절했습니다. |
| GUI·배포 | Qt 기본 Windows 플랫폼에서 주요 화면 6개를 초기화했습니다. PyInstaller onedir를 ZIP으로 묶고 한글·공백 경로에 풀었습니다. Python 관련 환경 변수와 PATH를 정리한 별도 작업 폴더에서 GUI가 번들 Worker에 연결되고 SQLite 기록을 읽어 공개 PASS를 확인했습니다. |
| 자격증명 | 일회용 합성 키로 Windows 자격 증명 관리자의 저장, URL별 조회, 삭제를 확인했습니다. |

### 실제 모델 호출

| 항목 | 관찰값 |
| --- | --- |
| 제공자·모델 | 로컬 Ollama, `gemma4-12b-uncensored-official:latest` |
| 모델 digest | `5b62a3b1b159f6753eb52ce0b1e8d620147a295d354dd8afca4993ff006a7e26` |
| 조건 | 공개 합성 지시 `Reply with the single letter x.`, temperature 0, num_predict 768 |
| 응답 | 후보 `x`, 제공자 보고 입력 23토큰·출력 60토큰, 어댑터 측정 1,172ms |
| 별도 관찰 | 앞서 다른 합성 지시에 num_predict 192를 사용했을 때 내용이 빈 응답은 INVALID_RESPONSE로 거절됐습니다. |

해당 모델은 개발 PC에서 연결을 확인할 때 사용했습니다. 배포본에는 모델이나 가중치를 포함하지 않습니다. 실제 연구용 DSL, 분석 모듈, trainer, 숨김 정답은 제공되지 않아 연구 모델 학습·DSL 정확도·독립 평가 성능은 측정하지 않았습니다.

## 재현 명령

저장소 루트에서 Windows PowerShell로 실행합니다.

```powershell
uv sync --locked --python 3.12
uv run --locked python -m pytest -q
uv run --locked python scripts/export_protocol.py --check
$env:PYTHONPATH = (Resolve-Path src).Path
uv run --locked python -m recheck --smoke "$env:TEMP/recheck-source.json"
uv run --locked python scripts/build_windows.py
Get-Content -Encoding utf8 release/build-info.json
Get-FileHash release/Recheck-windows-x64.zip -Algorithm SHA256
```

소스 smoke는 `frozen=false`, 패키징 smoke는 `frozen=true`입니다. 둘 다 `qt_platform=windows`, `worker_ready=true`, 후보 3회와 `public_verdict=PASS`를 확인했습니다. 빌드 스크립트는 검증에 사용한 ZIP을 그대로 `release/`에 둡니다. 외부 trainer가 준비된 환경에서는 다음 명령으로 **실제 배포 Worker**의 학습·취소와 변경 파일 차단을 다시 검사할 수 있습니다.

```powershell
$latestBuild = Get-ChildItem -Directory dist | Sort-Object Name -Descending | Select-Object -First 1
$env:RECHECK_TEST_WORKER = (Resolve-Path (Join-Path $latestBuild.FullName 'Recheck/RecheckWorker.exe')).Path
uv run --locked python -m pytest -q tests/test_worker_training.py
Remove-Item Env:RECHECK_TEST_WORKER
```

## 깨끗한 Windows 사용자 환경에서 할 수동 점검

다음 절차는 Python과 Node.js가 설치되지 않은 별도 계정 또는 VM을 위한 것입니다. 개발 PC에서 수행한 자동 검증과 별개이며 해당 VM 수동 점검은 미실행입니다.

1. 배포 ZIP의 SHA-256을 배포 체크섬과 대조하고 전체를 한글·공백이 있는 폴더에 풉니다. 설치 폴더에 쓰기 권한이 없는 일반 사용자로 `Recheck.exe`를 더블클릭합니다.
2. 콘솔 창 없이 **시작** 화면이 뜨고 미설정 모듈 상태가 표시되는지 확인합니다. 기본 시연에서 세 번째 후보가 공개 통과하는지 확인합니다.
3. 장기 실행 시연을 시작한 뒤 **작업 취소**를 누릅니다. 이력에 cancelled가 남고 작업 관리자에서 해당 Worker가 사라지는지 확인합니다.
4. 장기 실행 중 창을 닫은 뒤 다시 엽니다. 이어서 별도 작업에서 앱을 강제 종료하고 재시작합니다. 강제 종료한 작업이 interrupted로 복구되고 새 모델 호출이 시작되지 않아야 합니다.
5. 시연 이력을 공개 JSON/CSV로 내보내 원문 로그나 개인 경로가 없는지 확인합니다. 평가 인계 ZIP에는 최종 후보 원본과 요청·manifest가 있어야 합니다.
6. 배포 폴더의 복사본에서 Worker를 제외하고 실행해 전체 ZIP을 다시 풀라는 안내를 확인합니다. Qt 런타임 자체가 빠지면 Windows 로더 단계에서 시작이 중단될 수 있습니다.
