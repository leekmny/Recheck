from pathlib import Path

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QScrollArea,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from recheck.adapters.modules import register_module
from recheck.contracts.protocol import Policy
from recheck.core.fixtures import fixture_task
from recheck.credentials import delete_key, save_key
from recheck.resources import build_info
from recheck.ui.models import ModelsPage
from recheck.ui.widgets import (
    STYLE,
    TaskThread,
    button,
    formatted,
    group,
    page,
    row,
    spin,
    viewer,
)
from recheck.worker.supervisor import supervise

SCENARIOS = {
    "repair": "정적 거절과 오답을 거쳐 통과",
    "static_fail": "정적 검사 실패",
    "public_fail": "공개 실행 실패",
    "budget": "후보 예산 소진",
    "repeat": "같은 후보 반복",
    "slow": "장기 실행 · 취소",
    "timeout": "시간 초과",
}


class MainWindow(QMainWindow):
    job_done = Signal(object)

    def __init__(self, store, root):
        super().__init__()
        self.store, self.root = store, Path(root)
        self.thread = None
        self.active_id = None
        self.closing = False
        self.setWindowTitle("Recheck")
        self.resize(1080, 750)
        self.setMinimumSize(820, 580)
        self.setFont(QFont("Malgun Gothic", 10))
        self.setStyleSheet(STYLE)
        body = QWidget()
        body.setObjectName("body")
        self.setCentralWidget(body)
        split = QHBoxLayout(body)
        split.setContentsMargins(0, 0, 0, 0)
        split.setSpacing(0)
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(175)
        menu = QVBoxLayout(rail)
        brand = QLabel("Recheck")
        brand.setObjectName("brand")
        menu.addWidget(brand)
        self.navigation = QListWidget()
        self.navigation.setObjectName("navigation")
        self.navigation.setAccessibleName("작업 메뉴")
        self.navigation.addItems(
            ["시작", "데이터", "모델 · 학습", "실행", "이력 · 보고서", "설정"]
        )
        menu.addWidget(self.navigation)
        split.addWidget(rail)
        self.pages = QStackedWidget()
        split.addWidget(self.pages)
        self.models = ModelsPage(self)
        for panel in (
            self.overview_page(),
            self.data_page(),
            self.models.widget,
            self.run_page(),
            self.history_page(),
            self.settings_page(),
        ):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidget(panel)
            self.pages.addWidget(scroll)
        self.navigation.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.navigation.setCurrentRow(0)
        self.stop_control = button("작업 취소", self.stop)
        self.statusBar().addPermanentWidget(self.stop_control)
        self.stop_control.setEnabled(False)
        self.statusBar().showMessage("준비")
        self.refresh()

    def overview_page(self):
        panel, layout = page("시작")
        top = group(layout, "연구 환경")
        self.capabilities = QLabel()
        self.capabilities.setWordWrap(True)
        top.addWidget(self.capabilities)
        row(
            top,
            button("데이터 가져오기", self.import_dataset),
            button("모델 연결", lambda: self.navigation.setCurrentRow(2)),
            button("모듈 설정", lambda: self.navigation.setCurrentRow(5)),
        )
        demo = group(layout, "내장 시연")
        demo.addWidget(
            QLabel(
                "합성 문제로 후보 생성, 정적 검사, 공개 실행과 수정 이력을 확인합니다."
            )
        )
        self.scenario = QComboBox()
        for key, name in SCENARIOS.items():
            self.scenario.addItem(name, key)
        row(demo, self.scenario, button("시연 실행", self.demo, True))
        layout.addStretch()
        return panel

    def data_page(self):
        panel, layout = page("데이터")
        self.dataset = QComboBox()
        self.dataset.currentIndexChanged.connect(self.update_tasks)
        row(
            layout,
            QLabel("데이터셋"),
            self.dataset,
            button("Manifest 가져오기", self.import_dataset, True),
        )
        self.task_list = QListWidget()
        self.task_list.currentRowChanged.connect(self.show_task)
        layout.addWidget(self.task_list, 1)
        self.task_view = viewer()
        layout.addWidget(self.task_view, 2)
        return panel

    def run_page(self):
        panel, layout = page("실행")
        top = group(layout, "연구 실행")
        self.task_choice, self.model_choice = QComboBox(), QComboBox()
        form = QFormLayout()
        form.addRow("데이터 · 문제", self.task_choice)
        form.addRow("제공자 모델", self.model_choice)
        top.addLayout(form)
        saved = self.store.get_setting("policy", {})
        self.candidates = spin(1, 100, saved.get("max_candidates", 4))
        self.seconds = spin(1, 86400, saved.get("timeout_seconds", 60))
        self.tokens = spin(1, 1000000, saved.get("max_tokens", 2048))
        self.seed = spin(0, 2147483647, saved.get("seed", 1))
        row(
            top,
            QLabel("후보 수"),
            self.candidates,
            QLabel("제한 시간(초)"),
            self.seconds,
            QLabel("생성 토큰"),
            self.tokens,
            QLabel("Seed"),
            self.seed,
        )
        row(top, button("실행 시작", self.real_run, True))
        self.activity_label = QLabel("실행할 문제와 모델을 선택하세요.")
        layout.addWidget(self.activity_label)
        self.activity = viewer()
        layout.addWidget(self.activity, 1)
        return panel

    def history_page(self):
        panel, layout = page("이력 · 보고서")
        self.history_grid = QTableWidget(0, 6)
        self.history_grid.setHorizontalHeaderLabels(
            ["문제", "모드", "작업 상태", "정적", "공개", "독립 평가"]
        )
        self.history_grid.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self.history_grid.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.history_grid.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.history_grid.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_grid.itemSelectionChanged.connect(self.show_history)
        layout.addWidget(self.history_grid, 2)
        self.run_tabs = QTabWidget()
        self.run_summary, self.history_view = viewer(), viewer()
        self.run_tabs.addTab(self.run_summary, "후보와 수정 이력")
        self.run_tabs.addTab(self.history_view, "상세 기록")
        layout.addWidget(self.run_tabs, 3)
        row(
            layout,
            button("재현 실행", self.replay),
            button("두 실행 비교", self.compare),
            button("공개 JSON", lambda: self.export("json")),
            button("공개 CSV", lambda: self.export("csv")),
        )
        row(
            layout,
            button("평가 인계 ZIP", lambda: self.export("handoff")),
            button("내부 근거 ZIP", lambda: self.export("evidence")),
            button("평가 결과 가져오기", self.import_evaluation),
        )
        return panel

    def settings_page(self):
        panel, layout = page("설정")
        files = group(layout, "분석 모듈")
        self.module_info = QLabel()
        self.module_info.setWordWrap(True)
        files.addWidget(self.module_info)
        row(
            files,
            button("정적 모듈 등록", lambda: self.module("static")),
            button("동적 모듈 등록", lambda: self.module("dynamic")),
        )
        workspace = group(layout, "작업 공간")
        label = QLabel(str(self.root))
        label.setWordWrap(True)
        workspace.addWidget(label)
        row(workspace, button("다음 실행의 작업 폴더 선택", self.choose_root))
        credentials = group(layout, "제공자 자격증명")
        self.key_url = QLineEdit("http://127.0.0.1:11434")
        self.secret = QLineEdit()
        self.secret.setEchoMode(QLineEdit.EchoMode.Password)
        self.secret.setPlaceholderText("API 키")
        row(
            credentials,
            self.key_url,
            self.secret,
            button("키 저장", self.save_secret),
            button("키 삭제", self.remove_secret),
        )
        limits = group(layout, "생성 · 검증 제한")
        self.advanced = viewer()
        self.advanced.setReadOnly(False)
        self.advanced.setMaximumHeight(160)
        defaults = Policy().model_dump() | self.store.get_setting("advanced_policy", {})
        self.advanced_names = set(defaults) - {
            "max_candidates",
            "max_tokens",
            "timeout_seconds",
            "seed",
        }
        self.advanced.setPlainText(
            formatted(
                {key: defaults[key] for key in defaults if key in self.advanced_names}
            )
        )
        limits.addWidget(self.advanced)
        row(limits, button("제한 저장", self.save_limits))
        layout.addStretch()
        return panel

    def save_limits(self):
        import json

        try:
            values = json.loads(self.advanced.toPlainText())
            if not isinstance(values, dict) or set(values) != self.advanced_names:
                raise ValueError("표시된 정책 필드의 값을 수정해 주세요.")
            Policy.model_validate(values)
            self.store.set_setting("advanced_policy", values)
            self.statusBar().showMessage("다음 실행에 적용할 제한을 저장했습니다.")
        except ValueError as exc:
            self.message(str(exc))

    def save_secret(self):
        if self.secret.text() and self.key_url.text().strip():
            try:
                save_key(self.key_url.text().strip(), self.secret.text())
                self.secret.clear()
                self.statusBar().showMessage("Windows 자격 증명 관리자에 저장했습니다.")
            except Exception as exc:
                self.message(str(exc))

    def remove_secret(self):
        try:
            delete_key(self.key_url.text().strip())
            self.statusBar().showMessage("해당 주소의 키를 삭제했습니다.")
        except Exception as exc:
            self.message(str(exc))

    def choose_root(self):
        path = QFileDialog.getExistingDirectory(self, "작업 폴더 선택", str(self.root))
        if path:
            QSettings().setValue("workspace", path)
            self.statusBar().showMessage("다음 실행부터 선택한 작업 폴더를 사용합니다.")

    def message(self, text):
        QMessageBox.information(self, "Recheck", str(text)[:3000])

    def busy(self):
        if self.thread:
            self.statusBar().showMessage("현재 작업이 끝난 뒤 시작해 주세요.")
            return True
        return False

    def background(self, title, work, done=None, can_cancel=False, failed=None):
        if self.busy():
            return
        thread = TaskThread(work, self)
        self.thread = thread
        self.stop_control.setEnabled(can_cancel)
        self.statusBar().showMessage(title)
        thread.progress.connect(self.progress)

        def finish():
            self.thread = None
            self.stop_control.setEnabled(False)
            self.active_id = None
            if thread.error:
                self.statusBar().showMessage(thread.error)
                self.activity.appendPlainText(thread.error)
                if failed:
                    failed(thread.error)
            elif done:
                try:
                    done(thread.value)
                except Exception as exc:
                    self.statusBar().showMessage(str(exc))
            else:
                self.statusBar().showMessage("완료")
            self.refresh()
            self.job_done.emit(
                thread.value if not thread.error else {"error": thread.error}
            )
            thread.deleteLater()
            if self.closing:
                self.close()

        thread.finished.connect(finish)
        thread.start()

    def progress(self, text):
        self.statusBar().showMessage(text)
        self.activity.appendPlainText(text[:2000])

    def stop(self):
        if self.thread:
            self.thread.cancel.set()
            self.stop_control.setEnabled(False)
            self.statusBar().showMessage("작업을 종료하는 중입니다.")

    def closeEvent(self, event):
        if self.thread:
            self.closing = True
            self.stop()
            event.ignore()
        else:
            super().closeEvent(event)

    def import_dataset(self):
        if self.busy():
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "데이터 manifest", "", "JSON / JSON Lines (*.json *.jsonl)"
        )
        if path:
            self.background(
                "데이터를 검사하는 중입니다.",
                lambda c, p: self.store.import_dataset(Path(path)),
                lambda _: self.statusBar().showMessage("데이터를 등록했습니다."),
            )

    def module(self, kind):
        if self.busy():
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "신뢰하는 모듈 등록 파일", "", "JSON (*.json)"
        )
        if path:

            def work(c, p):
                registration = register_module(Path(path), kind)
                self.store.set_setting(kind, registration)

            self.background("모듈과 파일 해시를 검사하는 중입니다.", work)

    def policy(self):
        return self.store.get_setting("advanced_policy", {}) | {
            "max_candidates": self.candidates.value(),
            "timeout_seconds": self.seconds.value(),
            "max_tokens": self.tokens.value(),
            "seed": self.seed.value(),
        }

    def demo(self):
        if self.busy():
            return
        scenario = self.scenario.currentData()
        policy = self.policy()
        self.launch(fixture_task(), policy, "fixture", {"scenario": scenario})

    def real_run(self):
        if self.busy():
            return
        task, profile = self.task_choice.currentData(), self.model_choice.currentData()
        if not task or not profile:
            self.message("데이터를 가져오고 모델 · 학습에서 모델 연결을 검사해 주세요.")
            return
        policy = self.policy()
        self.store.set_setting("policy", policy)
        config = {
            "model": profile,
            "static": self.store.get_setting("static"),
            "dynamic": self.store.get_setting("dynamic"),
        }
        self.launch(task, policy, "real", config)

    def launch(self, task, policy, mode, config, parent=None, kind="pipeline"):
        if self.busy():
            return
        try:
            config = dict(config) | build_info()
            run_id = self.store.create_run(
                task, policy, mode, parent_run_id=parent, kind=kind, config=config
            )
        except Exception as exc:
            self.message(str(exc))
            return
        self.active_id = run_id
        self.navigation.setCurrentRow(3)
        self.activity_label.setText(
            f"{'합성 시연' if mode == 'fixture' else '연구 작업'}  ·  {run_id}"
        )
        self.activity.clear()

        def finished(_):
            detail = self.store.detail(run_id)
            self.progress(f"{detail['run_status']}  ·  {detail['termination_reason']}")
            self.activity.appendPlainText(self.attempt_text(detail))
            if kind == "training" and detail["run_status"] == "completed":
                result = detail["result"]["training"]
                if result.get("checkpoint"):
                    self.models.keep_checkpoint(result["checkpoint"])

        self.background(
            "Worker를 시작합니다.",
            lambda c, p: supervise(
                self.store, self.root, run_id, policy["timeout_seconds"], c, p
            ),
            finished,
            can_cancel=True,
        )

    def refresh(self):
        datasets = self.store.datasets()
        profiles = self.store.get_setting("models", [])
        selected_data, selected_task = (
            self.dataset.currentData(),
            self.task_choice.currentData(),
        )
        selected_model = self.model_choice.currentText()
        self.dataset.blockSignals(True)
        self.dataset.clear()
        self.task_choice.clear()
        self.models.train_data.clear()
        for data in datasets:
            key = (data["dataset_id"], data["dataset_version"])
            name = f"{key[0]} · {key[1]}"
            self.dataset.addItem(name, key)
            self.models.train_data.addItem(name, key)
            for task in self.store.tasks(*key):
                self.task_choice.addItem(name + " / " + task["task_id"], task)
        for i in range(self.dataset.count()):
            if self.dataset.itemData(i) == selected_data:
                self.dataset.setCurrentIndex(i)
        for i in range(self.task_choice.count()):
            if self.task_choice.itemData(i) == selected_task:
                self.task_choice.setCurrentIndex(i)
        self.dataset.blockSignals(False)
        self.update_tasks()
        self.model_choice.clear()
        for profile in profiles:
            self.model_choice.addItem(
                profile["model_id"] + " · " + profile["base_url"], profile
            )
        if selected_model:
            self.model_choice.setCurrentText(selected_model)
        self.models.refresh()
        module_lines = []
        for key, title in (("static", "정적 분석"), ("dynamic", "공개 실행")):
            reg = self.store.get_setting(key)
            if not reg:
                module_lines.append(f"{title}    NOT_CONFIGURED · 모듈 필요")
                continue
            desc = reg["descriptor"]
            caps = desc["capabilities"]
            languages = ", ".join(d["id"] + " " + d["version"] for d in desc["dsl"])
            module_lines.append(
                f"{title}    {desc['adapter_id']} {desc['adapter_version']} · "
                + f"{', '.join(desc['supported_os'])} · {desc['runtime']} · {languages}"
            )
            if key == "dynamic":
                supported = (
                    caps["time_limit"]
                    and caps["memory_limit"]
                    and caps["isolation"].lower() != "none"
                )
                module_lines.append(
                    f"격리: {caps['isolation']} · 모듈 선언: "
                    + (
                        "시간·메모리 제한 지원"
                        if supported
                        else "UNSUPPORTED · 요구 기능 미충족"
                    )
                )
        self.module_info.setText("\n".join(module_lines))
        self.capabilities.setText(
            f"등록 데이터셋   {len(datasets)}개\n연결 검사한 모델   {len(profiles)}개\n"
            + "\n".join(module_lines)
        )
        self.load_history()

    def update_tasks(self, *_):
        key = self.dataset.currentData()
        self.visible_tasks = self.store.tasks(*key) if key else []
        self.task_list.clear()
        self.task_list.addItems(
            [f"{t['task_id']}   ·   {t['split']}" for t in self.visible_tasks]
        )
        self.task_list.setCurrentRow(0)
        if not self.visible_tasks:
            self.task_view.setPlainText(
                "등록한 데이터셋의 문제와 공개 예시가 여기에 표시됩니다."
            )

    def show_task(self, index):
        if 0 <= index < len(self.visible_tasks):
            self.task_view.setPlainText(formatted(self.visible_tasks[index]))

    def load_history(self):
        ids = self.selected_runs()
        self.history_rows = self.store.history()
        self.history_grid.blockSignals(True)
        self.history_grid.setRowCount(len(self.history_rows))
        for i, item in enumerate(self.history_rows):
            values = [
                item.get("task_id"),
                "합성 시연" if item["mode"] == "fixture" else item["kind"],
                item["run_status"],
                item.get("static_verdict"),
                item.get("public_verdict"),
                item.get("independent_evaluation_status"),
            ]
            for col, val in enumerate(values):
                cell = QTableWidgetItem(str(val or "—"))
                cell.setData(Qt.ItemDataRole.UserRole, item["run_id"])
                self.history_grid.setItem(i, col, cell)
        self.history_grid.blockSignals(False)
        if self.history_rows:
            target = next(
                (
                    i
                    for i, v in enumerate(self.history_rows)
                    if ids and v["run_id"] == ids[0]
                ),
                0,
            )
            self.history_grid.selectRow(target)
        self.show_history()

    def selected_runs(self):
        return [
            self.history_grid.item(idx.row(), 0).data(Qt.ItemDataRole.UserRole)
            for idx in self.history_grid.selectionModel().selectedRows()
            if self.history_grid.item(idx.row(), 0)
        ]

    @staticmethod
    def attempt_text(detail):
        lines = [
            f"실행 {detail['run_id']}",
            f"종료 사유   {detail.get('termination_reason')}",
            f"최종 후보   {detail.get('final_candidate_sha256') or '없음'}",
        ]
        for event in detail["events"]:
            entry = event.get("payload", {})
            if event["type"] == "candidate":
                lines.extend(["", f"후보   {entry['candidate_id']}", entry["source"]])
            elif event["type"] == "verdict":
                lines.append(
                    f"정적   {entry['static_verdict']}     공개   {entry['public_verdict']}"
                )
            elif event["type"] == "feedback":
                lines.append("수정 피드백   " + formatted(entry["feedback"]))
            elif event["type"] in {"log", "error", "diagnostic"}:
                lines.append(
                    str(
                        entry.get("line", entry.get("message", entry.get("detail", "")))
                    )
                )
        return "\n".join(lines)

    def show_history(self, *_):
        ids = self.selected_runs()
        if ids:
            detail = self.store.detail(ids[0])
            self.run_summary.setPlainText(self.attempt_text(detail))
            self.history_view.setPlainText(formatted(detail))
        else:
            self.run_summary.setPlainText("기록된 실행이 없습니다.")
            self.history_view.clear()

    def compare(self):
        ids = self.selected_runs()
        if len(ids) != 2:
            self.message("Ctrl 키를 눌러 비교할 실행 두 개를 선택하세요.")
            return
        self.run_tabs.setCurrentIndex(0)
        self.run_summary.setPlainText(
            "\n\n".join(self.attempt_text(self.store.detail(id_)) for id_ in ids)
        )

    def replay(self):
        ids = self.selected_runs()
        if self.busy() or len(ids) != 1:
            return
        d = self.store.detail(ids[0])
        self.launch(d["task"], d["policy"], d["mode"], d["config"], ids[0], d["kind"])

    def export(self, kind):
        ids = self.selected_runs()
        if self.busy() or len(ids) != 1:
            return
        ext = kind if kind in {"csv", "json"} else "zip"
        path, _ = QFileDialog.getSaveFileName(
            self, "내보내기", f"{ids[0]}-{kind}.{ext}", f"{ext.upper()} (*.{ext})"
        )
        if path:
            method = {
                "handoff": self.store.export_handoff,
                "evidence": self.store.export_evidence,
            }.get(kind, self.store.export_summary)
            self.background(
                "파일을 내보내는 중입니다.",
                lambda c, p: method(ids[0], Path(path)),
                lambda _: self.statusBar().showMessage("내보내기를 마쳤습니다."),
            )

    def import_evaluation(self):
        if self.busy():
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "독립 평가 집계", "", "JSON (*.json)"
        )
        if path:
            self.background(
                "평가 요청과 대조하는 중입니다.",
                lambda c, p: self.store.import_evaluation(Path(path)),
            )
