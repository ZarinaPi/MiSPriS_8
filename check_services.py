"""Проверка реальных HTTP-запросов после запуска двух сервисов.
python check_services.py          — только чтение
python check_services.py --register — тестовая регистрация с удалением созданной записи
"""
import argparse
import os
import uuid
import requests

BOM = os.environ.get('BOM_BASE_URL', 'http://127.0.0.1:5001').rstrip('/')
CLASSIFIER = os.environ.get('CLASSIFIER_BASE_URL', 'http://127.0.0.1:5000').rstrip('/')


def call(method, url, expected=200, **kwargs):
    r = requests.request(method, url, timeout=15, **kwargs)
    if r.status_code != expected:
        raise RuntimeError(f'{method} {url}: ожидалось {expected}, получено {r.status_code}: {r.text}')
    return r.json()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--register', action='store_true', help='создать и удалить тестовую машину')
    args = parser.parse_args()
    print('Classifier:', call('GET', CLASSIFIER + '/health'))
    print('BOM:', call('GET', BOM + '/health'))
    assert call('GET', CLASSIFIER + '/api/class/25')['id_class'] == 25
    assert call('GET', BOM + '/api/bom/car-classes')['tree']
    for pid in (12, 13, 14, 15):
        data = call('GET', BOM + f'/api/configurator/variants/{pid}/check')
        assert data['valid'] and data['checked_constraints'] == 11, data
        info = call('GET', BOM + f'/api/bom/product/{pid}/registration-data')
        assert info['product']['id_product'] == pid and len(info['configuration']) == 8
        call('GET', BOM + f'/api/bom/product/{pid}/cars')
        print(f'Вариант {pid}: OK, 11 ограничений, 8 характеристик')
    for order, cost in [(1, 12116000), (2, 8760000)]:
        result = call('GET', BOM + f'/api/orders/{order}')
        assert result['total_cost'] == cost, result
        print(f'Заказ {order}: OK')
    if args.register:
        name = 'TEST-' + uuid.uuid4().hex[:8].upper()
        car_id = None
        try:
            # Намеренно ошибочный класс для электрического варианта.
            call('POST', BOM + '/api/bom/product/14/register-car', expected=422,
                 json={'short_name': name, 'id_class': 5})
            info = call('POST', BOM + '/api/bom/product/12/register-car', expected=201,
                        json={'short_name': name, 'id_class': 3})
            car_id = info['id_car']
            details = call('GET', CLASSIFIER + f'/api/car/{car_id}/details')
            assert details['bom_product_id'] == 12
            values = {p['code']: p['value'] for p in details['flexible_parameters']}
            assert values['ENGINE_POWER'] == 150 and values['ENGINE_VOLUME'] == 1.6 and values['FUEL_CONSUMPTION'] == 7.5
            attrs = {p['enum_name']: p['value'] for p in details['enum_attributes']}
            assert attrs['Тип топлива'] == 'Бензин' and attrs['Тип КПП'] == 'Автомат' and attrs['Тип привода'] == 'Передний'
            linked = call('GET', BOM + '/api/bom/product/12/cars')
            assert any(c['id_car'] == car_id for c in linked['cars'])
            print('Регистрация и обратный поиск машины: OK')
        finally:
            if car_id is not None:
                call('DELETE', CLASSIFIER + f'/api/car/{car_id}')
                print('Тестовая машина удалена')
    print('Все запрошенные проверки пройдены')


if __name__ == '__main__':
    main()
