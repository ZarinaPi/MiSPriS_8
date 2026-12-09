"""Читает проверенную конфигурацию из BOM и готовит её к локальной записи."""
import math
import requests
from flask import current_app
from database import db
from models.car_class import CarClass
from models.enumeration import Enumeration, EnumValue, ClassEnum, CarEnumValue
from models.parameter import Parameter, ClassParameter, CarParameter


class IntegrationError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def positive_id(value, field):
    if isinstance(value, str) and value.isascii() and value.isdigit():
        value = int(value)
    if type(value) is not int or value <= 0:
        raise IntegrationError(f'{field} must be a positive integer')
    return value


def fetch_configuration(product_id):
    base = current_app.config['BOM_BASE_URL'].rstrip('/')
    try:
        response = requests.get(f'{base}/api/bom/product/{product_id}/registration-data', timeout=4)
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise IntegrationError('BOM недоступен или вернул некорректный ответ', 503) from exc
    if not isinstance(data, dict):
        raise IntegrationError('Некорректный ответ BOM', 502)
    if response.status_code != 200:
        status = response.status_code if 400 <= response.status_code < 500 or response.status_code == 503 else 502
        raise IntegrationError(data.get('error', 'Ошибка BOM'), status)
    if not isinstance(data.get('product'), dict) or data['product'].get('id_product') != product_id or not isinstance(data.get('configuration'), dict):
        raise IntegrationError('Некорректный ответ BOM', 502)
    return data


# Сопоставление по кодам BOM, а не по числовым ID из другой БД.
ENUM_MAP = {
    'FUEL': ('Тип топлива', {'PETROL': 'Бензин', 'DIESEL': 'Дизель', 'ELECTRIC': 'Электричество', 'HYBRID': 'Гибрид'}),
    'TRANSMISSION': ('Тип КПП', {'MANUAL': 'Механика', 'AUTOMATIC': 'Автомат', 'ROBOT': 'Робот', 'CVT': 'Вариатор'}),
    'DRIVE': ('Тип привода', {'FRONT': 'Передний', 'REAR': 'Задний', 'AWD': 'Полный'}),
}
NUMERIC_CODES = {'ENGINE_VOLUME', 'ENGINE_POWER', 'DOORS', 'SEATS', 'FUEL_CONSUMPTION'}


def prepare_configuration(product_id, target_class):
    snapshot = fetch_configuration(product_id)
    ancestors = [target_class.id_class] + [p.id_class for p in target_class.get_all_parents()]
    if snapshot['product'].get('classifier_class_id') not in ancestors:
        raise IntegrationError('Выбранный класс не соответствует классу изделия BOM', 422)
    values = snapshot['configuration']
    if not (NUMERIC_CODES | ENUM_MAP.keys()) <= values.keys():
        raise IntegrationError('В BOM отсутствуют необходимые характеристики автомобиля', 422)
    fuel = values['FUEL'].get('enum_code')
    is_electric_class = any(c.short_name == 'ELECTRO' for c in [target_class] + target_class.get_all_parents())
    if (fuel == 'ELECTRIC') != is_electric_class:
        raise IntegrationError('Тип топлива не соответствует электрическому/обычному классу автомобиля', 422)
    numbers, enums = [], []
    for code in sorted(NUMERIC_CODES):
        spec = values[code]
        param = Parameter.query.filter_by(code=code).first()
        if param is None or param.value_type not in ('integer', 'numeric'):
            raise IntegrationError(f'В Classifier не настроен параметр {code}', 422)
        link = next((l for cid in ancestors if (l := db.session.get(ClassParameter, (cid, param.id_param))) is not None), None)
        if link is None:
            raise IntegrationError(f'Параметр {code} недоступен выбранному классу', 422)
        value = spec.get('value')
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise IntegrationError(f'Некорректное значение {code}', 422)
        if (param.unit.short_name if param.unit else None) != spec.get('unit'):
            raise IntegrationError(f'Не совпадают единицы измерения {code}', 422)
        if param.value_type == 'integer' and int(value) != value:
            raise IntegrationError(f'{code}: требуется целое число', 422)
        if (link.min_value is not None and value < link.min_value) or (link.max_value is not None and value > link.max_value):
            raise IntegrationError(f'{code}: значение вне диапазона Classifier', 422)
        numbers.append((param.id_param, float(value) if param.value_type == 'numeric' else None, int(value) if param.value_type == 'integer' else None))
    for code, (enum_name, translations) in ENUM_MAP.items():
        label = translations.get(values[code].get('enum_code'))
        enum = Enumeration.query.filter_by(name=enum_name).all()
        if len(enum) != 1 or label is None:
            raise IntegrationError(f'Не настроено перечисление {code}', 422)
        enum = enum[0]
        if not any(db.session.get(ClassEnum, (cid, enum.id_enum)) is not None for cid in ancestors):
            raise IntegrationError(f'Перечисление {enum_name} недоступно выбранному классу', 422)
        matches = EnumValue.query.filter_by(id_enum=enum.id_enum, value=label).all()
        if len(matches) != 1:
            raise IntegrationError(f'Не найдено однозначное значение {enum_name}: {label}', 422)
        enums.append((enum.id_enum, matches[0].id_value))
    # Существующие диапазоны каталога вычисляются из точных значений,
    # а не копируются из другой БД. Не оставляем старый диапазон при перепривязке.
    clear_enums = []
    volume = values['ENGINE_VOLUME']['value']
    consumption = values['FUEL_CONSUMPTION']['value']
    ranges = {
        'Расход топлива': ('до 7 л/100км' if consumption <= 7 else
                          '7–10 л/100км' if consumption <= 10 else
                          '10–15 л/100км' if consumption <= 15 else None),
        'Объем двигателя': ('до 1.6 л' if volume <= 1.6 else
                            '1.6–2.0 л' if volume <= 2 else 'от 2.0 л'),
    }
    for name, label in ranges.items():
        enum = Enumeration.query.filter_by(name=name).first()
        if enum is None:
            continue
        clear_enums.append(enum.id_enum)
        if fuel != 'ELECTRIC' and label is not None and any(db.session.get(ClassEnum, (cid, enum.id_enum)) is not None for cid in ancestors):
            value = EnumValue.query.filter_by(id_enum=enum.id_enum, value=label).first()
            if value is not None:
                enums.append((enum.id_enum, value.id_value))
    return numbers, enums, clear_enums


def save_configuration(car_id, prepared):
    """В той же транзакции, что и запись cars; commit выполняется в маршруте."""
    numbers, enums, clear_enums = prepared
    assigned_enums = {eid for eid, _ in enums}
    for enum_id in clear_enums:
        if enum_id not in assigned_enums:
            row = db.session.get(CarEnumValue, (car_id, enum_id))
            if row is not None:
                db.session.delete(row)
    for param_id, real, integer in numbers:
        row = db.session.get(CarParameter, (car_id, param_id))
        if row is None:
            row = CarParameter(id_car=car_id, id_param=param_id)
            db.session.add(row)
        row.val_r, row.val_int = real, integer
        row.val_str = row.val_datetime = row.enum_val = None
    for enum_id, value_id in enums:
        row = db.session.get(CarEnumValue, (car_id, enum_id))
        if row is None:
            row = CarEnumValue(id_car=car_id, id_enum=enum_id)
            db.session.add(row)
        row.id_value = value_id
