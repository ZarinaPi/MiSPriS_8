from flask import Blueprint, request, jsonify
from sqlalchemy.orm import joinedload
from sqlalchemy.exc import IntegrityError
from database import db
from models.car_class import Car, CarClass
from bom_client import IntegrationError, positive_id, prepare_configuration, save_configuration

car_bp = Blueprint('car', __name__)


def _error(message, status=400):
    db.session.rollback()
    return jsonify(error=message), status


def _data():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise IntegrationError('Expected JSON object')
    return data


def _class(value):
    clazz = db.session.get(CarClass, positive_id(value, 'id_class'))
    if clazz is None:
        raise IntegrationError('Class not found', 404)
    return clazz


@car_bp.route('/api/car/add', methods=['POST'])
def add_car():
    try:
        data = _data()
        name = data.get('short_name')
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 20:
            raise IntegrationError('short_name must contain 1–20 characters')
        target = _class(data.get('id_class'))
        product_id = data.get('bom_product_id')
        prepared = None
        if product_id is not None:
            product_id = positive_id(product_id, 'bom_product_id')
            prepared = prepare_configuration(product_id, target)
        new_car = Car(short_name=name.strip(), id_class=target.id_class, bom_product_id=product_id)
        db.session.add(new_car)
        db.session.flush()
        if prepared is not None:
            save_configuration(new_car.id_car, prepared)
        db.session.commit()
        return jsonify(status='created', id_car=new_car.id_car, bom_product_id=new_car.bom_product_id, car=new_car.to_dict()), 201
    except IntegrationError as exc:
        return _error(str(exc), exc.status)
    except IntegrityError:
        return _error('Автомобиль с таким номером уже существует или нарушена целостность данных', 409)
    except Exception:
        return _error('Не удалось создать автомобиль', 500)


@car_bp.route('/api/car/<int:id_car>', methods=['DELETE'])
def delete_car(id_car):
    car = db.session.get(Car, id_car)
    if car is None:
        return _error('Car not found', 404)
    # Удаляем дочерние значения только при успешном удалении автомобиля.
    from models.parameter import CarParameter
    from models.enumeration import CarEnumValue
    from models.ho import HOPosition
    if HOPosition.query.filter_by(id_car=id_car).first() is not None:
        return _error('Автомобиль используется в хозяйственной операции', 409)
    try:
        CarParameter.query.filter_by(id_car=id_car).delete(synchronize_session=False)
        CarEnumValue.query.filter_by(id_car=id_car).delete(synchronize_session=False)
        db.session.delete(car)
        db.session.commit()
        return jsonify(status='deleted'), 200
    except IntegrityError:
        return _error('Автомобиль используется в других записях', 409)
    except Exception:
        return _error('Не удалось удалить автомобиль', 500)


@car_bp.route('/api/car/<int:id_car>', methods=['PUT'])
def update_car(id_car):
    car = db.session.get(Car, id_car)
    if car is None:
        return _error('Car not found', 404)
    try:
        data = _data()
        target = _class(data['id_class']) if 'id_class' in data else car.car_class
        product_id = data.get('bom_product_id', car.bom_product_id)
        if product_id is not None:
            product_id = positive_id(product_id, 'bom_product_id')
        prepared = None
        if product_id is not None and (product_id != car.bom_product_id or target.id_class != car.id_class):
            prepared = prepare_configuration(product_id, target)
        if 'short_name' in data:
            name = data['short_name']
            if not isinstance(name, str) or not name.strip() or len(name.strip()) > 20:
                raise IntegrationError('short_name must contain 1–20 characters')
            car.short_name = name.strip()
        car.id_class = target.id_class
        car.bom_product_id = product_id
        if prepared is not None:
            save_configuration(car.id_car, prepared)
        db.session.commit()
        return jsonify(status='updated', car=car.to_dict()), 200
    except IntegrationError as exc:
        return _error(str(exc), exc.status)
    except IntegrityError:
        return _error('Нарушена целостность данных', 409)
    except Exception:
        return _error('Не удалось изменить автомобиль', 500)


@car_bp.route('/api/cars', methods=['GET'])
def get_cars():
    cars = Car.query.options(joinedload(Car.car_class)).all()
    return jsonify(cars=[c.to_dict() for c in cars]), 200


@car_bp.route('/api/cars/<int:id_class>', methods=['GET'])
def get_cars_by_class(id_class):
    clazz = db.session.get(CarClass, id_class)
    if clazz is None:
        return _error('Class not found', 404)
    class_ids = [c.id_class for c in [clazz] + clazz.get_all_children()]
    cars = Car.query.filter(Car.id_class.in_(class_ids)).options(joinedload(Car.car_class)).all()
    return jsonify(cars=[c.to_dict() for c in cars]), 200


@car_bp.route('/api/cars/by-bom-product/<int:bom_product_id>', methods=['GET'])
def get_cars_by_bom_product(bom_product_id):
    cars = Car.query.filter_by(bom_product_id=bom_product_id).options(joinedload(Car.car_class)).all()
    return jsonify(bom_product_id=bom_product_id, cars=[c.to_dict() for c in cars], count=len(cars)), 200
