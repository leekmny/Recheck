# 모델과 외부 trainer 연결

## Ollama

모델 · 학습 화면에서 운영 중인 서버의 기본 주소와 설치된 모델 ID를 입력하고 연결 검사를 실행한다. 로컬 서버의 기본 주소는 `http://127.0.0.1:11434`다. 키가 필요한 게이트웨이는 설정 화면에서 같은 주소의 자격증명을 등록한다. URL의 사용자 정보, 쿼리, 프래그먼트는 거절한다.

어댑터는 모델 목록에서 선택한 ID를 확인하고 생성 요청 전후의 digest를 대조한다. 태그를 생략하면 Ollama의 `:latest` 표기도 확인한다. digest가 없는 서버에서는 모델 ID만 확인할 수 있다. 생성에는 `POST /api/chat`의 단일 비스트리밍 응답을 사용한다. 전체 응답은 내부 실행 기록에 보존하고, 메시지 전체를 코드 블록 하나가 둘러쌌을 때는 울타리를 제거한 내용을 후보 소스로 전달한다. 측정 시간, 요청 옵션, 공급자가 반환한 토큰 수를 기록한다. seed 지원 여부는 미확인으로 둔다. [모델 목록 API](https://docs.ollama.com/api/tags) · [채팅 API](https://docs.ollama.com/api/chat)

체크포인트를 연결할 때는 로컬 바이트의 SHA-256을 다시 계산한다. 현재 어댑터는 GGUF 헤더, 제공자의 GGUF 형식, 모델 digest, `POST /api/show`의 Modelfile에서 확인한 단일 FROM 가중치 blob 해시까지 대조한다. 모델의 manifest digest와 가중치 파일의 해시는 다를 수 있다. 변환이나 병합이 필요한 파일, 경로만 알려 주고 가중치 해시를 제공하지 않는 서버는 연결 상태가 BLOCKED로 남는다. URL이나 태그 이름만 일치하는 파일을 학습 모델로 선택하지 않는다.

## 학습 작업

1. 데이터 화면에서 train 작업이 있는 공개 데이터셋을 등록한다.
2. 모델 · 학습의 외부 학습 탭에서 신뢰하는 trainer 실행 파일과 버전을 등록한다. Python trainer는 별도 설치된 Python 3 인터프리터와 스크립트를 각각 선택한다. 등록할 때 인터프리터를 시험 실행하고 두 파일의 해시를 보관한다.
3. 데이터셋, 기본 모델 식별자, trainer의 설정 JSON, seed, 전체 기한을 지정한다. 작업 시작 시 실행 파일과 스크립트 해시를 다시 확인한다.
4. 학습을 시작하면 Worker가 새 작업 폴더를 만들고 검증된 train/dev 행만 투영한 manifest와 요청 정본을 저장한다. 작업 폴더의 복사본을 trainer에 넘긴다. 완료 시 결과의 요청 해시와 파일 경로를 확인하고 체크포인트를 정본 디렉터리에 원자적으로 복사한다.

실행 형태는 다음과 같다. 인자는 개별 문자열로 전달하며 경로에 공백이나 한글이 있어도 따로 따옴표를 넣을 필요가 없다.

```text
trainer.exe --request request.json --response result.json
python.exe trainer.py --request request.json --response result.json
```

기준 디렉터리는 해당 작업 전용 `work/`다. 요청에는 `protocol_version`, `manifest_path`, `manifest_sha256`, `dataset_id`, `dataset_version`, `trainer`, `base_model`, `config`, `config_sha256`, `seed`, `timeout_seconds`, `request_sha256`가 들어간다. UTF-8 JSON에서 키를 정렬하고 구분자를 쉼표와 콜론으로 고정한다. 공백, BOM, 끝 줄바꿈, ASCII 강제 이스케이프는 사용하지 않는다. `request_sha256`는 그 필드를 추가하기 전 객체의 정본 바이트 해시다.

Trainer는 성공 시 종료 코드 0과 다음 구조의 UTF-8 파일을 남긴다. `checkpoint`는 작업 폴더 바로 아래에 새로 생성한 일반 파일 이름이다. 별도 디렉터리, 링크, NTFS 스트림, 다른 작업의 결과는 수집하지 않는다. 실행 파일과 trainer 스크립트 이외의 외부 패키지 및 GPU 드라이버 버전은 trainer 담당자가 별도로 기록해야 한다.

```json
{"checkpoint":"trained.gguf","format":"gguf","request_sha256":"요청에서 받은 64자리 해시"}
```

`tests/fixtures/trainer_harness.py`는 CPU에서 바이트 표식을 하나 쓰는 합성 trainer다. 등록할 때 테스트용 합성 trainer를 선택한다. 설정 `{"delay_seconds":20}`으로 취소 경로도 확인할 수 있다. 학습 성능 측정에는 실제 trainer와 데이터가 필요하다.

## 취소와 수명 관리

Windows 10 이상에서 Worker와 외부 모듈을 시작할 때 `PROC_THREAD_ATTRIBUTE_JOB_LIST`로 생성 순간에 Job Object에 넣는다. 표준 입출력 핸들만 상속한다. 준비 완료 표식 대기, 작업, 종료 대기에 각각 기한이 있다. 두 출력 스트림을 동시에 읽고 스트림마다 마지막 128 KiB를 보관한다. 라이브 로그 전달은 줄당 8 KiB, 스트림당 약 128 KiB 또는 2,048줄까지다. 모듈·trainer는 Windows 실행에 필요한 환경 변수만 상속한다.

실행이 끝나면 남은 자손도 정리한다. 소유 프로세스가 강제 종료되면 Windows가 마지막 Job 핸들을 닫으면서 해당 트리를 종료한다. 공용 Ollama 서버는 이 트리에 들어가지 않는다. 취소할 때 클라이언트 측 통신을 중단하며 서버에서 이미 시작한 계산이 언제 끝나는지는 제공자에 달려 있다. 외부 trainer는 사용자의 권한으로 실행되므로 신뢰하는 프로그램을 등록해야 한다. DSL 실행기의 샌드박스와 자원 제한은 동적 분석 모듈에서 제공한다. [Windows 프로세스 생성 속성](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute)
