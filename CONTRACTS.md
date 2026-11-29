# Recheck 공개 검증 계약

통합 코어와 두 분석 모듈은 `recheck.pipeline` 버전 `1.0.0`을 사용한다. 현재 요청과 응답에는 이 버전만 허용한다. 계약을 바꿀 때는 정적·동적·실험 담당자와 필드, 이관 방법, 계약 테스트를 함께 검토한다.

## 등록과 호출

설정에서 담당 단계에 맞는 등록 JSON을 선택한다. [등록 스키마](src/recheck/contracts/schemas/module-registration.json)에 맞춰 OS 이름(Windows에서는 `Windows`), DSL ID와 버전, 필요한 런타임, 모듈 버전, 격리 방식과 제한 지원 여부를 적는다. 동적 모듈은 시간·메모리 제한과 격리 지원을 선언해야 한다. 실제 보장 수준과 근거는 담당 모듈의 문서와 자체 시험에서 확인한다. Windows Job Object는 앱이 시작한 프로세스의 수명을 관리한다.

`executable`은 실행 파일이다. 스크립트라면 명시적으로 설치한 인터프리터를 `executable`, 스크립트를 `entrypoint`에 넣는다. 실행에 관여하는 추가 코드나 리소스는 `resources`에 나열한다. 상대 경로의 기준은 등록 JSON의 디렉터리다. [정적 등록 예](modules/static/registration.example.json)와 [동적 등록 예](modules/dynamic/registration.example.json)의 경로를 실제 파일에 맞게 바꾼다. 등록 시 파일을 해싱하고 실행 전마다 다시 확인한다. 하나라도 달라지면 파일을 검토하고 다시 등록해야 한다. 모듈이 선언하지 않은 런타임·DLL·외부 서비스까지 같은 바이너리임을 증명할 수는 없다.

실행 인터페이스는 다음과 같다.

```text
<executable> [entrypoint] --request <작업 디렉터리/request.json> --response <작업 디렉터리/response.json>
```

코어는 셸을 통하지 않고 인자 배열로 실행한다. 각 호출의 현재 디렉터리는 별도 임시 폴더다. 모듈은 UTF-8 JSON 응답 파일을 닫고 종료 코드 0을 반환한다. 비정상 종료, 스키마 위반, 시작 실패, 프로토콜 시간 초과는 실행 인프라 오류로 기록한다. 내부 근거에는 모듈 로그의 제한된 꼬리 부분이 남는다. 코어는 요청을 DB에 먼저 보관하고 모듈에는 그 복사본을 넘긴다. 등록 모듈은 신뢰하는 팀 코드여야 한다. 파일 경로 검사는 같은 사용자 권한을 가진 외부 프로세스를 격리하지 않는다.

## 바이트와 식별자

정본 JSON은 키 정렬, 공백 없는 구분자, 유니코드 원문, UTF-8, BOM·끝 개행 없음으로 인코딩한다. NaN과 Infinity는 허용하지 않는다. Python의 기준 구현은 `json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")`다. 다른 언어의 모듈은 받은 요청 파일 바이트에 직접 SHA-256을 적용하면 된다. 요청 자체에는 `request_sha256`을 넣지 않는다.

- `request_sha256`은 후보, 예시, 전체 정책과 요청 문맥을 포함한 요청 바이트의 SHA-256이다. `candidate_sha256`은 줄바꿈을 포함한 후보 문자열의 UTF-8 바이트 해시다.
- `adapter_sha256`은 파일 내용을 식별한다. 등록 외부 모듈의 경우 실행 파일(키 `0`), 선택 진입점(`1`), 의존 파일(`2`부터)의 SHA-256을 문자열 키 JSON으로 정본화한 뒤 해싱한다. 진입점이 없으면 키 `1`은 생략한다.
- 응답은 요청의 protocol·버전, run/attempt/request/candidate ID, 후보 해시, adapter ID·버전·해시와 단계를 그대로 돌려준다. 하나라도 다르면 `CONTRACT_ERROR`다.
- 정적 검사를 통과한 후 동적 요청에 정적 요청 ID·요청 해시·검증된 응답 해시·후보 해시·`valid` 판정을 포함한다. 응답 해시는 타입 검증 후 생략된 선택 필드의 기본값까지 채운 JSON의 정본 바이트를 사용한다. 첫 버전은 후보 원문을 전달한다.

[요청 스키마](src/recheck/contracts/schemas/module-request.json)와 [응답 스키마](src/recheck/contracts/schemas/module-response.json)는 허용 필드, 타입과 단계별 분기를 규정한다. Pydantic 모델과 스키마는 같은 정의에서 생성한다. 스키마가 표현하지 못하는 연결 관계, 후보 해시, 공개 예시의 정확한 일대일 대응도 런타임에서 검사한다.

## 판정과 근거

정적 응답의 `status=ok`는 `valid` 또는 `invalid`를 동반한다. `unsupported` 상태에는 `unsupported`, 내부 오류 상태 `error`에는 `unavailable` 판정을 쓴다. 진단에는 코드와 공개된 오류 메시지를 넣고 가능한 경우 1부터 시작하는 줄·열을 적는다. 진단 메시지는 수정 프롬프트로 전달될 수 있으므로 내부 경로, 키, 비공개 자료를 쓰지 않는다. [정적 요청](examples/protocol/static-request.json)과 [정상 응답](examples/protocol/static-valid.json)의 해시는 서로 대조할 수 있다.

공개 실행 모듈은 실제 비교 규칙을 소유한다. 계획된 예시가 하나 이상 있어야 하며 `results`에 각 예시 ID가 정확히 한 번씩 있어야 한다. 각 결과는 `actual`, `comparison`, 상태, 밀리초 단위 실행 시간을 제공한다. 메모리를 측정할 수 있으면 바이트 단위로 기록한다. 정상 실행은 비교 `match` 또는 `mismatch`를 반환한다. 모든 예시가 `ok/match`일 때만 현재 후보에 `PASS`를 부여한다. [공개 실행 요청](examples/protocol/dynamic-request.json)과 [오답 응답](examples/protocol/dynamic-mismatch.json)을 참고한다.

모듈이 확인한 후보 오류는 `candidate_error`, 제한 초과는 `time_limit` 또는 `memory_limit`이며 비교는 `unavailable`이다. 제한 초과 행에는 `limit_reason`으로 `time` 또는 `memory`를 적는다. 측정된 후보 오류와 오답은 공개 피드백으로 수정할 수 있다. 엔진 자체의 `error`, `unsupported`, 비교 불가, 응답 누락은 공개 통과나 후보 수정 근거가 될 수 없다.

모듈에서 수집할 파일은 응답의 `artifacts`에 작업 루트 기준 상대 경로·바이트 크기·SHA-256을 기록한다. 일반 파일만 허용하며 링크·재분석 지점·하드링크, 경로 역행, 장치 경로, 요청과 응답 파일은 거절한다. 한 파일당 최대 4 MiB, 호출당 16개·합계 8 MiB다. 수명 관리자가 자식 프로세스를 정리한 뒤 파일을 읽어 해시·크기를 대조한다. DB에 등록한 바이트는 내부 근거 내보내기에 쓰인다.

## 실행 정책과 재생성

[정책 스키마](src/recheck/contracts/schemas/policy.json)에는 최대 후보 수, 전체 시간, 모듈 응답 시간, 생성 토큰, 후보 실행 요청 한도, seed 등이 있다. 모델에는 남은 예산 이하의 `num_predict`를 요청한다. 사용량이 없으면 다음 호출 예산에서 요청 상한만큼 차감하되 측정 사용량은 미상으로 남긴다. 기본 정책에서는 같은 후보 해시와 같은 공개 실패 내용이 `repeat_limit`번 나오면 종료한다. `repeat_on`을 `candidate` 또는 `feedback`으로 지정하면 해당 항목만 비교한다. 후보 수나 예산을 다 쓰면 마지막 판정과 실패 이력을 보관한다. 새 후보의 공개 검증이 통과하면 그 후보의 판정과 해시를 선택한다.

모델에는 공개 문제 설명, DSL·제약·공개 예시, 이전 후보와 정적 또는 공개 실패 정보만 전달한다. 독립 평가 파일이나 그 집계 결과를 읽는 경로는 생성·수정 루프에 없다. [평가 결과 인계](evaluation/README.md)는 실행 종료 후 별도로 수행한다.

```powershell
uv run --frozen python scripts/export_protocol.py --check
uv run --frozen pytest tests/test_pipeline.py tests/test_pipeline_modules.py
```

계약 모델을 바꾼 경우 위 스크립트를 `--check` 없이 한 번 실행한 뒤 변경된 스키마·예제를 함께 검토한다. 앱 번들은 네 스키마를 `_internal/recheck/contracts/schemas/`에 포함한다.
