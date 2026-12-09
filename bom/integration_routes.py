
from flask import Blueprint, jsonify, request
from .database import db
from .models.product import Product
from .models.order_configuration import ProductConfigurationRole, VariantParameterValue
from .services.configuration_engine import check_variant, ConfigurationError
from .services.classifier_client import request_classifier, ClassifierError

integration_bp = Blueprint('integration', __name__)


@integration_bp.errorhandler(ClassifierError)
def external_error(exc):
    db.session.rollback()
    return jsonify(error=str(exc)), exc.status


@integration_bp.get('/api/bom/car-classes')
def car_classes():
    return jsonify(request_classifier('GET', '/api/class/tree'))


@integration_bp.get('/api/bom/product/<int:product_id>/registration-data')
def registration_data(product_id):
 
    product = db.session.get(Product, product_id)
    if product is None:
        return jsonify(error='Изделие BOM не найдено'), 404
    if product.product_type != 'assembly' or product.classifier_class_id is None:
        return jsonify(error='Изделие не связано с классом автомобиля'), 422
    role = db.session.get(ProductConfigurationRole, product_id)
    if role and role.role == 'CONFIGURABLE_TEMPLATE':
        return jsonify(error='Нельзя зарегистрировать шаблон; выберите вариант исполнения'), 422
    if not role or role.role != 'CONFIGURATION_VARIANT':
        return jsonify(error='Для автоматической передачи характеристик нужен вариант исполнения'), 422
    try:
        result = check_variant(product_id)
    except ConfigurationError as exc:
        return jsonify(error=str(exc)), 422
    if not result['valid']:
        return jsonify(error='Вариант нарушает ограничения', errors=result['errors']), 422
    rows = VariantParameterValue.query.filter_by(variant_product_id=product_id).all()
    values = {}
    for row in rows:
        values[row.parameter.code] = {
            'value': row.value(),
            'enum_code': row.enum_value.code if row.enum_value else None,
            'unit': row.parameter.unit.short_name if row.parameter.unit else None,
        }
    return jsonify(product=product.to_dict(), configuration=values)


@integration_bp.post('/api/bom/product/<int:product_id>/register-car')
def register_car(product_id):
 
    if not isinstance(data, dict):
        return jsonify(error='Ожидается JSON-объект'), 400

    result = request_classifier('POST', '/api/car/add', {
        'short_name': data.get('short_name'),
        'id_class': data.get('id_class'),
        'bom_product_id': product_id,
    })
    return jsonify(result), 201


@integration_bp.get('/api/bom/product/<int:product_id>/cars')
def linked_cars(product_id):
    if db.session.get(Product, product_id) is None:
        return jsonify(error='Изделие BOM не найдено'), 404
    return jsonify(request_classifier('GET', f'/api/cars/by-bom-product/{product_id}'))
