"""Соединение с PostgreSQL, которое восстанавливается после перезапуска базы."""

from contextlib import contextmanager
from threading import RLock

import psycopg


class Database:
    """Проверяет связь перед операцией и при обрыве открывает новое соединение.

    Прерванная операция не повторяется: запись могла успеть сохраниться. Внутри транзакции
    соединение не меняется, иначе её вторая часть выполнилась бы отдельно от первой.
    """

    def __init__(self, dsn):
        """Открывает первое соединение и сообщает об ошибке сразу при запуске."""
        self.dsn = dsn
        self._lock = RLock()
        self._depth = 0
        self._closed = False
        self._connection = self._connect()

    def _connect(self):
        """Создаёт соединение с ограничением времени запроса по умолчанию."""
        return psycopg.connect(
            self.dsn,
            autocommit=True,
            connect_timeout=3,
            options="-c statement_timeout=2500",
        )

    def _ready(self):
        """Возвращает рабочее соединение. Вне транзакции заменяет оборванное."""
        connection = self._connection
        if self._closed or self._depth:
            return connection
        status = connection.info.transaction_status
        if status in (
            psycopg.pq.TransactionStatus.INTRANS,
            psycopg.pq.TransactionStatus.INERROR,
        ):
            return connection
        if not connection.closed:
            try:
                connection.execute("")
            except psycopg.OperationalError:
                if not connection.closed:
                    raise
        if connection.closed:
            connection = self._connection = self._connect()
        return connection

    def execute(self, query, params=None):
        """Выполняет запрос один раз на проверенном соединении."""
        with self._lock:
            return self._ready().execute(query, params)

    @contextmanager
    def transaction(self):
        """Закрепляет одно соединение до конца транзакции, включая вложенные."""
        with self._lock:
            connection = self._ready()
            self._depth += 1
            try:
                with connection.transaction():
                    yield
            finally:
                self._depth -= 1

    def close(self):
        """Закрывает соединение навсегда: следующие операции его не восстановят."""
        with self._lock:
            self._closed = True
            self._connection.close()
