from typing import Callable, Optional
from PyQt5 import QtCore, QtWidgets


class Dropdown(QtWidgets.QComboBox):
    def __init__(self, parent=None, on_before_popup: Optional[Callable[[], None]] = None):
        super().__init__(parent)
        self.listView = None
        self.on_before_popup = on_before_popup

    def showPopup(self):
        if self.on_before_popup:
            self.on_before_popup()
        if not self.isEnabled() or not self.count():
            return
        if self.listView is None:
            self.listView = QtWidgets.QListView(self.window())
            self.listView.setObjectName("dropdownList")
            self.listView.setModel(self.model())
            self.listView.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
            self.listView.clicked.connect(self.selectIndex)
        self.listView.setCurrentIndex(self.model().index(self.currentIndex(), self.modelColumn()))
        parent = self.window()
        position = self.mapTo(parent, QtCore.QPoint(0, 0))
        rowHeight = max(30, self.listView.sizeHintForRow(0))
        desiredHeight = min(self.count() * rowHeight + 4, 240)
        below = parent.height() - position.y() - self.height()
        above = position.y()
        openBelow = below >= desiredHeight or below >= above
        available = below if openBelow else above
        height = max(0, min(desiredHeight, available))
        top = position.y() + self.height() if openBelow else position.y() - height
        self.listView.setGeometry(position.x(), top, min(self.width(), parent.width() - position.x()), height)
        self.listView.show()
        self.listView.raise_()
        self.listView.setFocus()
        QtWidgets.QApplication.instance().installEventFilter(self)

    def hidePopup(self):
        if self.listView is not None:
            self.listView.hide()
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)

    def selectIndex(self, index):
        if index.isValid() and index.flags() & QtCore.Qt.ItemIsEnabled:
            self.setCurrentIndex(index.row())
            self.activated.emit(index.row())
        self.hidePopup()
        self.setFocus()

    def eventFilter(self, watched, event):
        if self.listView is None or not self.listView.isVisible():
            return False
        if event.type() == QtCore.QEvent.KeyPress:
            if event.key() == QtCore.Qt.Key_Escape:
                self.hidePopup()
                self.setFocus()
                return True
            if event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter, QtCore.Qt.Key_Space):
                self.selectIndex(self.listView.currentIndex())
                return True
        if event.type() == QtCore.QEvent.MouseButtonPress:
            point = event.globalPos()
            if not self.listView.rect().contains(self.listView.mapFromGlobal(point)):
                self.hidePopup()
        elif event.type() in (QtCore.QEvent.Hide, QtCore.QEvent.Close, QtCore.QEvent.Resize):
            if watched is self.window():
                self.hidePopup()
        return False
