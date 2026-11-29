import json
from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from recheck.adapters.training import (
    check_mapping,
    register_checkpoint,
    register_trainer,
)
from recheck.ui.widgets import button, page, row, spin
from recheck.worker.jobs import provider


class ModelsPage:
    def __init__(self, window):
        self.w = window
        self.widget, layout = page("모델 · 학습")
        tabs = QTabWidget()
        layout.addWidget(tabs)
        model_tab = QWidget()
        column = QVBoxLayout(model_tab)
        form = QFormLayout()
        self.url = QLineEdit("http://127.0.0.1:11434")
        self.model_id = QLineEdit()
        self.model_id.setPlaceholderText("서버에 설치된 모델 ID 또는 태그")
        self.checkpoints = QComboBox()
        form.addRow("Ollama 주소", self.url)
        form.addRow("모델 ID", self.model_id)
        form.addRow("체크포인트 연결", self.checkpoints)
        column.addLayout(form)
        row(
            column,
            button("연결 검사 및 등록", self.connect_model, True),
            button("체크포인트 파일 등록", self.add_checkpoint),
        )
        self.status = QLabel("설치된 모델 ID를 입력하고 연결을 검사하세요.")
        self.status.setWordWrap(True)
        column.addWidget(self.status)
        column.addStretch()
        tabs.addTab(model_tab, "추론 모델")
        training = QWidget()
        column = QVBoxLayout(training)
        self.trainer_label = QLabel()
        self.trainer_label.setWordWrap(True)
        column.addWidget(self.trainer_label)
        row(column, button("외부 trainer 등록", self.add_trainer))
        self.train_data = QComboBox()
        self.base = QLineEdit()
        self.base.setPlaceholderText("trainer가 인식하는 기본 모델 식별자")
        self.config = QPlainTextEdit("{}")
        self.config.setMaximumHeight(90)
        self.seed = spin(0, 2147483647, 1)
        self.seconds = spin(1, 86400, 300)
        form = QFormLayout()
        for label, control in (
            ("train/dev 데이터셋", self.train_data),
            ("기본 모델", self.base),
            ("학습 설정 JSON", self.config),
            ("Seed", self.seed),
            ("제한 시간(초)", self.seconds),
        ):
            form.addRow(label, control)
        column.addLayout(form)
        row(column, button("학습 시작", self.train, True))
        column.addStretch()
        tabs.addTab(training, "외부 학습")

    def keep_checkpoint(self, checkpoint):
        store = self.w.store
        entries = [
            x
            for x in store.get_setting("checkpoints", [])
            if x["path"] != checkpoint["path"]
        ]
        store.set_setting("checkpoints", entries + [checkpoint])

    def add_checkpoint(self):
        if self.w.busy():
            return
        path, _ = QFileDialog.getOpenFileName(self.w, "체크포인트 선택")
        if path:

            def saved(cp):
                self.keep_checkpoint(cp)
                self.status.setText(
                    f"등록됨 · BLOCKED · 제공자 모델 연결 검사 필요\nSHA-256  {cp['sha256']}"
                )

            self.w.background(
                "체크포인트를 해싱하는 중입니다.",
                lambda c, p: register_checkpoint(path),
                saved,
            )

    def connect_model(self):
        if self.w.busy():
            return
        base_url, model_id = self.url.text().strip(), self.model_id.text().strip()
        if not model_id:
            self.w.message("모델 ID를 입력하세요.")
            return
        profile = {"base_url": base_url, "model_id": model_id}
        cp = self.checkpoints.currentData()

        def check(c, p):
            adapter = provider(profile)
            info = adapter.check(8)
            if cp:
                mapping = check_mapping(cp, adapter, timeout=10)
                if mapping.get("status") != "READY":
                    raise ValueError(f"BLOCKED · {mapping.get('reason')}")
                profile["checkpoint"] = cp
                profile["mapping"] = mapping
            profile["digest"] = info.get("digest")
            profiles = self.w.store.get_setting("models", [])
            retained = [
                x
                for x in profiles
                if (x["base_url"], x["model_id"]) != (base_url, model_id)
            ]
            self.w.store.set_setting("models", retained + [profile])
            return profile

        self.status.setText(f"연결 검사 중 · {model_id}")
        self.w.background(
            "제공자와 모델 형식을 검사하는 중입니다.",
            check,
            lambda item: self.status.setText(
                f"READY · {model_id}\nDigest  {item.get('digest') or 'unknown'}"
            ),
            failed=lambda message: self.status.setText(
                f"연결 확인 실패 · {model_id}\n{message}"
            ),
        )

    def refresh(self):
        selected = self.checkpoints.currentData()
        self.checkpoints.clear()
        self.checkpoints.addItem("제공자에 설치된 모델 직접 사용", None)
        for cp in self.w.store.get_setting("checkpoints", []):
            self.checkpoints.addItem(
                f"{Path(cp['path']).name}  ·  {cp['sha256'][:12]}", cp
            )
            if selected == cp:
                self.checkpoints.setCurrentIndex(self.checkpoints.count() - 1)
        trainer = self.w.store.get_setting("trainer")
        self.trainer_label.setText(
            f"등록된 trainer    {trainer['version']}"
            if trainer
            else "외부 trainer    NOT_CONFIGURED"
        )

    def add_trainer(self):
        if self.w.busy():
            return
        dialog = QDialog(self.w)
        dialog.setWindowTitle("신뢰하는 trainer 등록")
        body = QVBoxLayout(dialog)
        executable, script, version = QLineEdit(), QLineEdit(), QLineEdit()
        synthetic = QCheckBox("테스트용 합성 trainer")
        version.setPlaceholderText("버전")
        body.addWidget(
            QLabel(
                "실행 파일 또는 외부 Python 인터프리터와 trainer 스크립트를 선택하세요."
            )
        )

        def browse(field, pattern):
            path, _ = QFileDialog.getOpenFileName(dialog, "파일 선택", "", pattern)
            if path:
                field.setText(path)

        row(
            body,
            executable,
            button("실행 파일", lambda: browse(executable, "Programs (*.exe)")),
        )
        row(
            body,
            script,
            button("스크립트(선택)", lambda: browse(script, "Python (*.py)")),
        )
        body.addWidget(version)
        body.addWidget(synthetic)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        body.addWidget(buttons)
        if dialog.exec():
            args = (
                executable.text().strip(),
                version.text().strip(),
                script.text().strip() or None,
            )
            mode = synthetic.isChecked()

            def work(c, p):
                reg = register_trainer(*args)
                self.w.store.set_setting("trainer", reg | {"synthetic": mode})

            self.w.background("Trainer 실행 파일을 검사하는 중입니다.", work)

    def train(self):
        if self.w.busy():
            return
        trainer = self.w.store.get_setting("trainer")
        key = self.train_data.currentData()
        if not trainer or not key or not self.base.text().strip():
            self.w.message("Trainer를 등록하고 데이터셋과 기본 모델을 지정하세요.")
            return
        try:
            config = json.loads(self.config.toPlainText())
            if not isinstance(config, dict):
                raise ValueError("JSON 객체가 필요합니다.")
        except ValueError as exc:
            self.w.message(str(exc))
            return
        mode = "fixture" if trainer.get("synthetic") else "real"
        trainer = {k: v for k, v in trainer.items() if k != "synthetic"}
        self.w.launch(
            {"task_id": key[0], "dataset_id": key[0], "dataset_version": key[1]},
            {"timeout_seconds": self.seconds.value()},
            mode,
            {
                "trainer": trainer,
                "training_config": config,
                "seed": self.seed.value(),
                "base_model": self.base.text().strip(),
            },
            kind="training",
        )
