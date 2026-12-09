# функции для запросов между бд
import requests
from flask import current_app


class ClassifierError(Exception):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status

#функция запроса
def request_classifier(method, path, payload=None):
    base = current_app.config['CLASSIFIER_BASE_URL'].rstrip('/')
    try:
        response = requests.request(method, base + path, json=payload, timeout=10)
        result = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise ClassifierError('Classifier недоступен или вернул некорректный ответ', 503) from exc
    if not isinstance(result, dict):
        raise ClassifierError('Некорректный ответ Classifier', 502)
    if not 200 <= response.status_code < 300:
        status = response.status_code if 400 <= response.status_code < 500 or response.status_code == 503 else 502
        raise ClassifierError(result.get('error', 'Ошибка Classifier'), status)
    return result

#проверка внешнего класса
def validate_classifier_class_id(value):
    if value is None:
        return None
    if type(value) is not int or value <= 0:
        raise ClassifierError('classifier_class_id должен быть положительным целым числом или null', 400)
    result = request_classifier('GET', f'/api/class/{value}')
    if result.get('id_class') != value:
        raise ClassifierError('Некорректный ответ Classifier', 502)
    return value
