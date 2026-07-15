"""
PDF Toolkit - Editor PDF desktop leggero e modulare
====================================================
Versione 1.0

Funzionalità:
    1. Unisci (Merge)    - unisce due o più PDF in un unico file
    2. Dividi (Split)    - estrae un intervallo di pagine in un nuovo file
    3. Ruota Pagine      - ruota tutte o alcune pagine di 90/180/270 gradi
    4. Estrai Testo      - esporta il testo grezzo in un file .txt (UTF-8)

Stack:
    - GUI: PySide6 (Qt for Python, licenza LGPL, ridistribuibile)
    - Motore PDF: PyMuPDF (modulo 'fitz'): veloce e stabile per tutte
      e quattro le operazioni richieste (merge/split/rotate/text).
"""

import sys
import os

# --- Motore PDF --------------------------------------------------------------
import fitz  # PyMuPDF

# --- Qt ----------------------------------------------------------------------
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QTabWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QListWidget, QListWidgetItem, QLineEdit, QSpinBox,
    QComboBox, QCheckBox, QFileDialog, QMessageBox, QGroupBox,
    QAbstractItemView, QStatusBar,
)


# =============================================================================
#  1. LOGICA PDF (backend puro, indipendente dalla GUI)
# =============================================================================
# Ogni funzione lavora su percorsi di file, solleva un'eccezione in caso di
# errore e restituisce una stringa di esito. Sono richiamabili anche fuori
# dalla GUI (es. da script o test): questo mantiene la logica "modulare".

def pdf_merge(input_paths, output_path):
    """Unisce, nell'ordine dato, i PDF elencati in `input_paths`."""
    if len(input_paths) < 2:
        raise ValueError("Servono almeno due file PDF da unire.")

    result = fitz.open()  # documento vuoto di destinazione
    try:
        for path in input_paths:
            with fitz.open(path) as src:
                if not src.is_pdf:
                    raise ValueError(f"Non è un PDF valido: {os.path.basename(path)}")
                result.insert_pdf(src)
        # garbage=4 + deflate=True: pulisce e comprime l'output
        result.save(output_path, garbage=4, deflate=True)
    finally:
        result.close()
    return f"Uniti {len(input_paths)} file in:\n{output_path}"


def pdf_split(input_path, start_page, end_page, output_path):
    """Estrae le pagine da `start_page` a `end_page` (1-based, estremi inclusi)."""
    with fitz.open(input_path) as src:
        total = src.page_count
        if start_page < 1 or end_page > total or start_page > end_page:
            raise ValueError(
                f"Intervallo non valido: il documento ha {total} pagine "
                f"(richiesto {start_page}-{end_page})."
            )
        new_doc = fitz.open()
        try:
            # PyMuPDF usa indici 0-based: converto sottraendo 1
            new_doc.insert_pdf(src, from_page=start_page - 1, to_page=end_page - 1)
            new_doc.save(output_path, garbage=4, deflate=True)
        finally:
            new_doc.close()
    return f"Estratte le pagine {start_page}-{end_page} in:\n{output_path}"


def pdf_rotate(input_path, angle, output_path, pages=None):
    """
    Ruota le pagine del PDF.
    `angle` : 90, 180 o 270 gradi (senso orario, additivo su quello esistente).
    `pages` : lista di numeri di pagina (1-based) da ruotare; None = tutte.
    """
    if angle not in (90, 180, 270):
        raise ValueError("L'angolo deve essere 90, 180 o 270 gradi.")

    with fitz.open(input_path) as doc:
        total = doc.page_count
        if pages is None:
            target = range(total)  # tutte le pagine (indici 0-based)
        else:
            target = []
            for p in pages:
                if p < 1 or p > total:
                    raise ValueError(f"Pagina {p} fuori intervallo (1-{total}).")
                target.append(p - 1)

        for idx in target:
            page = doc[idx]
            # La rotazione è additiva: sommo a quella corrente e normalizzo a 360
            page.set_rotation((page.rotation + angle) % 360)

        doc.save(output_path, garbage=4, deflate=True)
    return f"Ruotate le pagine di {angle}° in:\n{output_path}"


def pdf_extract_text(input_path, output_path, pages=None):
    """
    Esporta il testo grezzo del PDF in un file .txt (UTF-8).
    `pages` : lista di numeri di pagina (1-based); None = intero documento.
    """
    parts = []
    with fitz.open(input_path) as doc:
        total = doc.page_count
        if pages is None:
            indices = range(total)
        else:
            indices = []
            for p in pages:
                if p < 1 or p > total:
                    raise ValueError(f"Pagina {p} fuori intervallo (1-{total}).")
                indices.append(p - 1)

        for idx in indices:
            page_text = doc[idx].get_text("text")  # estrazione testo semplice
            parts.append(f"----- Pagina {idx + 1} -----\n{page_text}")

    with open(output_path, "w", encoding="utf-8") as f:
        f.write("\n".join(parts))
    return f"Testo estratto in:\n{output_path}"


def pdf_page_count(input_path):
    """Restituisce il numero di pagine di un PDF (usato dalla GUI)."""
    with fitz.open(input_path) as doc:
        return doc.page_count


def parse_page_selection(text, total):
    """
    Interpreta stringhe tipo "1,3,5-8" e restituisce una lista ordinata e
    senza duplicati di numeri di pagina (1-based). Solleva ValueError se non
    valida.
    """
    pages = set()
    for chunk in text.replace(" ", "").split(","):
        if not chunk:
            continue
        if "-" in chunk:
            a, b = chunk.split("-", 1)
            a, b = int(a), int(b)
            if a > b:
                a, b = b, a
            pages.update(range(a, b + 1))
        else:
            pages.add(int(chunk))
    if not pages:
        raise ValueError("Nessuna pagina selezionata.")
    for p in pages:
        if p < 1 or p > total:
            raise ValueError(f"Pagina {p} fuori intervallo (1-{total}).")
    return sorted(pages)


# =============================================================================
#  2. WORKER THREAD (mantiene la GUI reattiva durante le operazioni)
# =============================================================================

class Worker(QThread):
    """Esegue una funzione in un thread separato ed emette il risultato."""
    finished_ok = Signal(str)   # emesso col messaggio di esito
    failed = Signal(str)        # emesso col messaggio d'errore

    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs

    def run(self):
        try:
            message = self._fn(*self._args, **self._kwargs)
            self.finished_ok.emit(message or "Operazione completata.")
        except Exception as exc:  # qualsiasi errore viene mostrato in GUI
            self.failed.emit(str(exc))


# =============================================================================
#  3. INTERFACCIA GRAFICA
# =============================================================================

PDF_FILTER = "File PDF (*.pdf)"


class FileSelectRow(QWidget):
    """Riga riutilizzabile: etichetta + campo (sola lettura) + bottone Sfoglia."""

    def __init__(self, label="File PDF:"):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel(label))
        self.edit = QLineEdit()
        self.edit.setReadOnly(True)
        self.edit.setPlaceholderText("Nessun file selezionato")
        row.addWidget(self.edit, stretch=1)
        self.btn = QPushButton("Sfoglia…")
        row.addWidget(self.btn)
        self.btn.clicked.connect(self._browse)
        self.on_selected = None  # callback opzionale: on_selected(path)

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "Seleziona PDF", "", PDF_FILTER)
        if path:
            self.edit.setText(path)
            if callable(self.on_selected):
                self.on_selected(path)

    def path(self):
        return self.edit.text().strip()


class MergeTab(QWidget):
    """Scheda 'Unisci': seleziona più PDF, riordina e unisce."""

    def __init__(self, main_window):
        super().__init__()
        self.main = main_window
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        info = QLabel("Aggiungi due o più PDF, ordinali e uniscili in un unico file.")
        info.setWordWrap(True)
        layout.addWidget(info)

        self.file_list = QListWidget()
        self.file_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        layout.addWidget(self.file_list, stretch=1)

        btn_row = QHBoxLayout()
        self.btn_add = QPushButton("Aggiungi file…")
        self.btn_remove = QPushButton("Rimuovi")
        self.btn_up = QPushButton("Su")
        self.btn_down = QPushButton("Giù")
        for b in (self.btn_add, self.btn_remove, self.btn_up, self.btn_down):
            btn_row.addWidget(b)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        self.btn_merge = QPushButton("Unisci e salva…")
        self.btn_merge.setObjectName("primary")
        layout.addWidget(self.btn_merge)

        self.btn_add.clicked.connect(self._add_files)
        self.btn_remove.clicked.connect(self._remove_selected)
        self.btn_up.clicked.connect(lambda: self._move(-1))
        self.btn_down.clicked.connect(lambda: self._move(1))
        self.btn_merge.clicked.connect(self._do_merge)

    def _add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Seleziona PDF", "", PDF_FILTER)
        for p in paths:
            self.file_list.addItem(QListWidgetItem(p))

    def _remove_selected(self):
        for item in self.file_list.selectedItems():
            self.file_list.takeItem(self.file_list.row(item))

    def _move(self, direction):
        row = self.file_list.currentRow()
        if row < 0:
            return
        new_row = row + direction
        if 0 <= new_row < self.file_list.count():
            item = self.file_list.takeItem(row)
            self.file_list.insertItem(new_row, item)
            self.file_list.setCurrentRow(new_row)

    def _do_merge(self):
        paths = [self.file_list.item(i).text() for i in range(self.file_list.count())]
        if len(paths) < 2:
            QMessageBox.warning(self, "Attenzione", "Aggiungi almeno due file PDF.")
            return
        out, _ = QFileDialog.getSaveFileName(self, "Salva PDF unito", "unito.pdf", PDF_FILTER)
        if not out:
            return
        self.main.run_task(pdf_merge, paths, out)


class SplitTab(QWidget):
    """Scheda 'Dividi': estrae un intervallo di pagine."""

    def __init__(self, main_window):
        super().__init__()
        self.main = main_window
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        info = QLabel("Estrai un intervallo di pagine e salvalo come nuovo PDF.")
        info.setWordWrap(True)
        layout.addWidget(info)

        self.file_row = FileSelectRow()
        self.file_row.on_selected = self._on_file_selected
        layout.addWidget(self.file_row)

        self.count_label = QLabel("Pagine totali: —")
        layout.addWidget(self.count_label)

        range_group = QGroupBox("Intervallo da estrarre")
        range_row = QHBoxLayout(range_group)
        range_row.addWidget(QLabel("Da pagina:"))
        self.spin_start = QSpinBox()
        self.spin_start.setRange(1, 1)
        range_row.addWidget(self.spin_start)
        range_row.addWidget(QLabel("a pagina:"))
        self.spin_end = QSpinBox()
        self.spin_end.setRange(1, 1)
        range_row.addWidget(self.spin_end)
        range_row.addStretch()
        layout.addWidget(range_group)

        self.btn_split = QPushButton("Estrai e salva…")
        self.btn_split.setObjectName("primary")
        layout.addWidget(self.btn_split)
        layout.addStretch()

        self.btn_split.clicked.connect(self._do_split)

    def _on_file_selected(self, path):
        try:
            total = pdf_page_count(path)
        except Exception as e:
            QMessageBox.critical(self, "Errore", f"Impossibile leggere il PDF:\n{e}")
            return
        self.count_label.setText(f"Pagine totali: {total}")
        for spin in (self.spin_start, self.spin_end):
            spin.setMaximum(total)
        self.spin_start.setValue(1)
        self.spin_end.setValue(total)

    def _do_split(self):
        path = self.file_row.path()
        if not path:
            QMessageBox.warning(self, "Attenzione", "Seleziona prima un file PDF.")
            return
        start, end = self.spin_start.value(), self.spin_end.value()
        if start > end:
            QMessageBox.warning(self, "Attenzione", "La pagina iniziale supera quella finale.")
            return
        out, _ = QFileDialog.getSaveFileName(self, "Salva PDF estratto", "estratto.pdf", PDF_FILTER)
        if not out:
            return
        self.main.run_task(pdf_split, path, start, end, out)


class RotateTab(QWidget):
    """Scheda 'Ruota': ruota tutte o alcune pagine."""

    def __init__(self, main_window):
        super().__init__()
        self.main = main_window
        self._total = 0
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        info = QLabel("Ruota tutte le pagine o solo un sottoinsieme, poi salva un nuovo PDF.")
        info.setWordWrap(True)
        layout.addWidget(info)

        self.file_row = FileSelectRow()
        self.file_row.on_selected = self._on_file_selected
        layout.addWidget(self.file_row)

        self.count_label = QLabel("Pagine totali: —")
        layout.addWidget(self.count_label)

        angle_row = QHBoxLayout()
        angle_row.addWidget(QLabel("Rotazione (senso orario):"))
        self.combo_angle = QComboBox()
        self.combo_angle.addItems(["90°", "180°", "270°"])
        angle_row.addWidget(self.combo_angle)
        angle_row.addStretch()
        layout.addLayout(angle_row)

        self.chk_all = QCheckBox("Applica a tutte le pagine")
        self.chk_all.setChecked(True)
        layout.addWidget(self.chk_all)

        page_row = QHBoxLayout()
        page_row.addWidget(QLabel("Pagine specifiche:"))
        self.edit_pages = QLineEdit()
        self.edit_pages.setPlaceholderText("es. 1,3,5-8")
        self.edit_pages.setEnabled(False)
        page_row.addWidget(self.edit_pages, stretch=1)
        layout.addLayout(page_row)

        self.btn_rotate = QPushButton("Ruota e salva…")
        self.btn_rotate.setObjectName("primary")
        layout.addWidget(self.btn_rotate)
        layout.addStretch()

        self.chk_all.toggled.connect(lambda checked: self.edit_pages.setEnabled(not checked))
        self.btn_rotate.clicked.connect(self._do_rotate)

    def _on_file_selected(self, path):
        try:
            self._total = pdf_page_count(path)
        except Exception as e:
            QMessageBox.critical(self, "Errore", f"Impossibile leggere il PDF:\n{e}")
            return
        self.count_label.setText(f"Pagine totali: {self._total}")

    def _do_rotate(self):
        path = self.file_row.path()
        if not path:
            QMessageBox.warning(self, "Attenzione", "Seleziona prima un file PDF.")
            return
        angle = int(self.combo_angle.currentText().replace("°", ""))
        pages = None
        if not self.chk_all.isChecked():
            try:
                pages = parse_page_selection(self.edit_pages.text(), self._total)
            except Exception as e:
                QMessageBox.warning(self, "Attenzione", f"Selezione pagine non valida:\n{e}")
                return
        out, _ = QFileDialog.getSaveFileName(self, "Salva PDF ruotato", "ruotato.pdf", PDF_FILTER)
        if not out:
            return
        self.main.run_task(pdf_rotate, path, angle, out, pages)


class ExtractTextTab(QWidget):
    """Scheda 'Estrai testo': esporta il testo in .txt."""

    def __init__(self, main_window):
        super().__init__()
        self.main = main_window
        self._total = 0
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        info = QLabel("Esporta il testo grezzo del PDF in un file .txt (UTF-8).")
        info.setWordWrap(True)
        layout.addWidget(info)

        self.file_row = FileSelectRow()
        self.file_row.on_selected = self._on_file_selected
        layout.addWidget(self.file_row)

        self.count_label = QLabel("Pagine totali: —")
        layout.addWidget(self.count_label)

        self.chk_all = QCheckBox("Estrai l'intero documento")
        self.chk_all.setChecked(True)
        layout.addWidget(self.chk_all)

        page_row = QHBoxLayout()
        page_row.addWidget(QLabel("Pagine specifiche:"))
        self.edit_pages = QLineEdit()
        self.edit_pages.setPlaceholderText("es. 1,3,5-8")
        self.edit_pages.setEnabled(False)
        page_row.addWidget(self.edit_pages, stretch=1)
        layout.addLayout(page_row)

        self.btn_extract = QPushButton("Estrai testo e salva…")
        self.btn_extract.setObjectName("primary")
        layout.addWidget(self.btn_extract)
        layout.addStretch()

        self.chk_all.toggled.connect(lambda checked: self.edit_pages.setEnabled(not checked))
        self.btn_extract.clicked.connect(self._do_extract)

    def _on_file_selected(self, path):
        try:
            self._total = pdf_page_count(path)
        except Exception as e:
            QMessageBox.critical(self, "Errore", f"Impossibile leggere il PDF:\n{e}")
            return
        self.count_label.setText(f"Pagine totali: {self._total}")

    def _do_extract(self):
        path = self.file_row.path()
        if not path:
            QMessageBox.warning(self, "Attenzione", "Seleziona prima un file PDF.")
            return
        pages = None
        if not self.chk_all.isChecked():
            try:
                pages = parse_page_selection(self.edit_pages.text(), self._total)
            except Exception as e:
                QMessageBox.warning(self, "Attenzione", f"Selezione pagine non valida:\n{e}")
                return
        out, _ = QFileDialog.getSaveFileName(self, "Salva testo", "testo.txt", "File di testo (*.txt)")
        if not out:
            return
        self.main.run_task(pdf_extract_text, path, out, pages)


class MainWindow(QMainWindow):
    """Finestra principale: contiene le quattro schede e coordina i worker."""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("PDF Toolkit 1.0")
        self.resize(660, 540)
        self._active_worker = None  # riferimento vivo al thread in corso

        self._tabs = QTabWidget()
        self._tabs.addTab(MergeTab(self), "Unisci")
        self._tabs.addTab(SplitTab(self), "Dividi")
        self._tabs.addTab(RotateTab(self), "Ruota")
        self._tabs.addTab(ExtractTextTab(self), "Estrai testo")
        self.setCentralWidget(self._tabs)

        self.setStatusBar(QStatusBar())
        self.statusBar().showMessage("Pronto")

    def run_task(self, fn, *args, **kwargs):
        """Avvia un'operazione PDF in background mantenendo la GUI reattiva."""
        if self._active_worker is not None and self._active_worker.isRunning():
            QMessageBox.information(self, "Attendere", "Un'operazione è già in corso.")
            return

        self.statusBar().showMessage("Operazione in corso…")
        self._tabs.setEnabled(False)

        worker = Worker(fn, *args, **kwargs)
        worker.finished_ok.connect(self._on_success)
        worker.failed.connect(self._on_error)
        worker.finished.connect(self._on_worker_finished)
        # È indispensabile tenere un riferimento, altrimenti il thread
        # verrebbe distrutto dal garbage collector prima di terminare.
        self._active_worker = worker
        worker.start()

    def _on_success(self, message):
        self.statusBar().showMessage("Completato")
        QMessageBox.information(self, "Fatto", message)

    def _on_error(self, message):
        self.statusBar().showMessage("Errore")
        QMessageBox.critical(self, "Errore", f"Operazione non riuscita:\n{message}")

    def _on_worker_finished(self):
        self._tabs.setEnabled(True)
        self.statusBar().showMessage("Pronto")
        self._active_worker = None


# --- Foglio di stile in stile Windows 11 -------------------------------------
STYLESHEET = """
QWidget {
    font-family: 'Segoe UI', 'Segoe UI Variable', sans-serif;
    font-size: 14px;
    color: #1b1b1b;
}
QMainWindow, QStatusBar { background-color: #f3f3f3; }
QTabWidget::pane {
    border: 1px solid #e0e0e0;
    border-radius: 8px;
    background: #ffffff;
    top: -1px;
}
QTabBar::tab {
    background: transparent;
    padding: 8px 18px;
    margin-right: 4px;
    border: none;
    border-radius: 6px;
    color: #444;
}
QTabBar::tab:selected { background: #ffffff; color: #0067c0; font-weight: 600; }
QTabBar::tab:hover:!selected { background: #eaeaea; }
QPushButton {
    background-color: #ffffff;
    border: 1px solid #d0d0d0;
    border-radius: 6px;
    padding: 7px 14px;
}
QPushButton:hover { background-color: #f5f5f5; border-color: #b8b8b8; }
QPushButton:pressed { background-color: #ebebeb; }
QPushButton#primary {
    background-color: #0067c0;
    color: #ffffff;
    border: none;
    font-weight: 600;
    padding: 9px 16px;
}
QPushButton#primary:hover { background-color: #0058a8; }
QPushButton#primary:pressed { background-color: #004e94; }
QLineEdit, QSpinBox, QComboBox {
    background: #ffffff;
    border: 1px solid #d0d0d0;
    border-radius: 6px;
    padding: 5px 8px;
}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus { border-color: #0067c0; }
QListWidget {
    background: #ffffff;
    border: 1px solid #d0d0d0;
    border-radius: 6px;
    padding: 4px;
}
QGroupBox {
    border: 1px solid #e0e0e0;
    border-radius: 8px;
    margin-top: 10px;
    padding: 10px;
    font-weight: 600;
}
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; }
"""


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")          # base neutra e coerente su Windows 11
    app.setStyleSheet(STYLESHEET)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
