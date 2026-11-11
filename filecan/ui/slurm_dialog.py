import os
from typing import Optional
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel,
    QTextEdit, QLineEdit, QComboBox, QMessageBox
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal

class CommandRunnerThread(QThread):
    finished_signal = pyqtSignal(int, str, str)

    def __init__(self, sftp_connection, command: str):
        super().__init__()
        self.conn = sftp_connection
        self.command = command

    def run(self):
        try:
            code, out, err = self.conn.exec_command(self.command)
            self.finished_signal.emit(code, out, err)
        except Exception as e:
            self.finished_signal.emit(-1, "", str(e))

class HpcToolsDialog(QDialog):
    """
    Dialog for running HPC/SLURM commands (squeue, sinfo, nvidia-smi, df -h, sbatch)
    directly on the remote cluster over the existing SSH/Jump connection.
    """
    def __init__(self, sftp_connection, parent=None):
        super().__init__(parent)
        self.conn = sftp_connection
        self.thread: Optional[CommandRunnerThread] = None
        self.setWindowTitle("HPC & Küme Araçları (SLURM / GPU / Disk)")
        self.resize(750, 480)
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)

        # Quick commands bar
        top_bar = QHBoxLayout()
        top_bar.addWidget(QLabel("<b>Hızlı Komutlar:</b>"))

        btn_squeue = QPushButton("İşlerim (squeue -u $USER)")
        btn_squeue.clicked.connect(lambda: self.run_command("squeue -u $USER"))
        top_bar.addWidget(btn_squeue)

        btn_sinfo = QPushButton("Küme Durumu (sinfo)")
        btn_sinfo.clicked.connect(lambda: self.run_command("sinfo"))
        top_bar.addWidget(btn_sinfo)

        btn_gpu = QPushButton("GPU Durumu (nvidia-smi)")
        btn_gpu.clicked.connect(lambda: self.run_command("nvidia-smi"))
        top_bar.addWidget(btn_gpu)

        btn_df = QPushButton("Disk Alanı (df -h)")
        btn_df.clicked.connect(lambda: self.run_command("df -h"))
        top_bar.addWidget(btn_df)

        layout.addLayout(top_bar)

        # Custom command bar
        cmd_bar = QHBoxLayout()
        cmd_bar.addWidget(QLabel("Özel Komut:"))
        self.cmd_input = QLineEdit()
        self.cmd_input.setPlaceholderText("Örn: squeue, sbatch job.sh, scancel 12345, ls -la /scratch")
        self.cmd_input.returnPressed.connect(self._run_custom)
        cmd_bar.addWidget(self.cmd_input)

        self.btn_run = QPushButton("Çalıştır")
        self.btn_run.setObjectName("primaryBtn")
        self.btn_run.clicked.connect(self._run_custom)
        cmd_bar.addWidget(self.btn_run)
        layout.addLayout(cmd_bar)

        # Output box
        self.output_text = QTextEdit()
        self.output_text.setReadOnly(True)
        self.output_text.setStyleSheet("font-family: monospace; background-color: #1a1a20; color: #a5d6a7;")
        layout.addWidget(self.output_text)

        # Bottom
        btn_close = QPushButton("Kapat")
        btn_close.clicked.connect(self.accept)
        layout.addWidget(btn_close, alignment=Qt.AlignmentFlag.AlignRight)

    def _run_custom(self):
        cmd = self.cmd_input.text().strip()
        if cmd:
            self.run_command(cmd)

    def run_command(self, cmd: str):
        if not self.conn.is_connected:
            QMessageBox.warning(self, "Bağlantı Yok", "Komut çalıştırmak için önce bir kümeye bağlanmalısınız.")
            return

        self.output_text.append(f"\n$ {cmd}")
        self.btn_run.setEnabled(False)

        self.thread = CommandRunnerThread(self.conn, cmd)
        self.thread.finished_signal.connect(self._on_command_finished)
        self.thread.start()

    def _on_command_finished(self, code: int, stdout: str, stderr: str):
        self.btn_run.setEnabled(True)
        if stdout:
            self.output_text.append(stdout)
        if stderr:
            self.output_text.append(f"<span style='color: #ff5252;'>{stderr}</span>")
        if code != 0:
            self.output_text.append(f"<span style='color: #ffb74d;'>[Çıkış Kodu: {code}]</span>")
        self.output_text.verticalScrollBar().setValue(self.output_text.verticalScrollBar().maximum())
