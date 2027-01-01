"""Release offscreen test windows in the shared Qt application."""


def delete_widget(window):
    from PySide6.QtCore import QCoreApplication, QEvent

    # close() normally just hides a widget. The test runner has no outer Qt event
    # loop to deliver deferred deletes, so release this window and its tree now.
    window.deleteLater()
    QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)


def close_window(window):
    window.close()
    delete_widget(window)
