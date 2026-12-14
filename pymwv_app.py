from __future__ import annotations

import math
import sys

from osgeo import ogr
from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QMainWindow,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QWidget,
)

from pymwv import MWVD
from ui.main_window_ui import Ui_MainWindow


NUMERIC_FIELD_TYPES = {ogr.OFTInteger, ogr.OFTInteger64, ogr.OFTReal}


def load_main_window() -> QWidget:
    window = QMainWindow()
    Ui_MainWindow().setupUi(window)
    return window


class GenerationWorker(QThread):
    succeeded = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, source_path: str, layer_name: str, weight_field: str, output_name: str):
        super().__init__()
        self.source_path = source_path
        self.layer_name = layer_name
        self.weight_field = weight_field
        self.output_name = output_name

    def run(self) -> None:
        data_source = None
        try:
            data_source = ogr.Open(self.source_path, 1)
            if data_source is None:
                raise ValueError("Não foi possível abrir a fonte vetorial para edição.")

            layer = data_source.GetLayerByName(self.layer_name)
            if layer is None:
                raise ValueError(f"A camada '{self.layer_name}' não foi encontrada.")

            weight_index = layer.GetLayerDefn().GetFieldIndex(self.weight_field)
            if weight_index < 0:
                raise ValueError(f"O campo '{self.weight_field}' não foi encontrado.")

            sites = []
            layer.ResetReading()
            for feature in layer:
                geometry = feature.GetGeometryRef()
                if geometry is None or ogr.GT_Flatten(geometry.GetGeometryType()) != ogr.wkbPoint:
                    raise ValueError("Todos os registros da camada devem conter uma geometria Point.")

                raw_weight = feature.GetField(weight_index)
                try:
                    weight = float(raw_weight)
                except (TypeError, ValueError):
                    raise ValueError("Todos os pesos devem ser números válidos.") from None
                if not math.isfinite(weight) or weight <= 0:
                    raise ValueError("Todos os pesos devem ser números positivos e finitos.")

                sites.append({"p": geometry.Clone(), "w": weight})

            if len(sites) < 2:
                raise ValueError("A camada precisa conter pelo menos dois pontos.")

            extent = MWVD().getLayerExtent(data_source, self.layer_name)
            output_layer = MWVD().getMWVLayer(
                sites, data_source, self.output_name, extent, layer.GetSpatialRef()
            )
            if output_layer is None:
                raise RuntimeError("O GDAL não conseguiu criar a camada de saída.")

            self.succeeded.emit(
                f"Diagrama gerado com {len(sites)} pontos na camada '{self.output_name}'."
            )
        except Exception as error:
            self.failed.emit(str(error))
        finally:
            data_source = None


def main() -> int:
    app = QApplication(sys.argv)
    window = load_main_window()

    source_path = window.findChild(QLineEdit, "sourcePathEdit")
    output_name = window.findChild(QLineEdit, "outputLayerEdit")
    layer_combo = window.findChild(QComboBox, "layerCombo")
    weight_combo = window.findChild(QComboBox, "weightCombo")
    browse_file = window.findChild(QPushButton, "browseFileButton")
    browse_folder = window.findChild(QPushButton, "browseFolderButton")
    load_button = window.findChild(QPushButton, "loadButton")
    generate_button = window.findChild(QPushButton, "generateButton")
    status_label = window.findChild(QWidget, "statusLabel")

    def show_error(message: str) -> None:
        QMessageBox.critical(window, "Erro", message)

    def browse_for_file() -> None:
        path, _ = QFileDialog.getOpenFileName(
            window,
            "Selecionar fonte vetorial",
            source_path.text(),
            "Fontes vetoriais (*.shp *.gpkg *.geojson *.json *.gml *.kml);;Todos os arquivos (*)",
        )
        if path:
            source_path.setText(path)

    def browse_for_folder() -> None:
        path = QFileDialog.getExistingDirectory(window, "Selecionar pasta vetorial", source_path.text())
        if path:
            source_path.setText(path)

    def load_layers() -> None:
        path = source_path.text().strip()
        if not path:
            show_error("Informe o caminho de um arquivo ou pasta vetorial.")
            return

        data_source = ogr.Open(path, 0)
        if data_source is None:
            show_error("Não foi possível abrir a fonte vetorial selecionada.")
            return

        available_layers = []
        for index in range(data_source.GetLayerCount()):
            layer = data_source.GetLayerByIndex(index)
            if ogr.GT_Flatten(layer.GetGeomType()) != ogr.wkbPoint:
                continue
            definition = layer.GetLayerDefn()
            numeric_fields = [
                definition.GetFieldDefn(field_index).GetName()
                for field_index in range(definition.GetFieldCount())
                if definition.GetFieldDefn(field_index).GetType() in NUMERIC_FIELD_TYPES
            ]
            if numeric_fields:
                available_layers.append((layer.GetName(), numeric_fields))
        data_source = None

        layer_combo.clear()
        weight_combo.clear()
        for name, fields in available_layers:
            layer_combo.addItem(name, fields)

        has_layers = bool(available_layers)
        layer_combo.setEnabled(has_layers)
        weight_combo.setEnabled(has_layers)
        generate_button.setEnabled(has_layers)
        if not has_layers:
            show_error("A fonte não contém camadas Point com campos numéricos.")
            return

        status_label.setText(f"{len(available_layers)} camada(s) de pontos carregada(s).")
        update_weight_fields()

    def update_weight_fields() -> None:
        weight_combo.clear()
        fields = layer_combo.currentData() or []
        weight_combo.addItems(fields)

    def start_generation() -> None:
        path = source_path.text().strip()
        layer_name = layer_combo.currentText()
        weight_field = weight_combo.currentText()
        output_layer = output_name.text().strip()
        if not path or not layer_name or not weight_field or not output_layer:
            show_error("Preencha a fonte, a camada, o campo de peso e o nome de saída.")
            return
        if output_layer == layer_name:
            show_error("O nome da saída deve ser diferente da camada de entrada.")
            return

        data_source = ogr.Open(path, 0)
        if data_source is None:
            show_error("Não foi possível abrir a fonte vetorial selecionada.")
            return
        existing_output = data_source.GetLayerByName(output_layer) is not None
        data_source = None
        if existing_output:
            answer = QMessageBox.question(
                window,
                "Substituir camada",
                f"A camada '{output_layer}' já existe. Deseja substituí-la?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

        for control in (browse_file, browse_folder, load_button, generate_button):
            control.setEnabled(False)
        layer_combo.setEnabled(False)
        weight_combo.setEnabled(False)
        status_label.setText("Calculando o diagrama…")

        worker = GenerationWorker(path, layer_name, weight_field, output_layer)

        def finish(message: str) -> None:
            status_label.setText(message)
            QMessageBox.information(window, "Concluído", message)

        def fail(message: str) -> None:
            status_label.setText("Não foi possível gerar o diagrama.")
            show_error(message)

        def restore_controls() -> None:
            for control in (browse_file, browse_folder, load_button):
                control.setEnabled(True)
            layer_combo.setEnabled(True)
            weight_combo.setEnabled(True)
            generate_button.setEnabled(True)
            window._generation_worker = None

        worker.succeeded.connect(finish)
        worker.failed.connect(fail)
        worker.finished.connect(restore_controls)
        window._generation_worker = worker
        worker.start()

    layer_combo.currentIndexChanged.connect(update_weight_fields)
    browse_file.clicked.connect(browse_for_file)
    browse_folder.clicked.connect(browse_for_folder)
    load_button.clicked.connect(load_layers)
    generate_button.clicked.connect(start_generation)

    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
