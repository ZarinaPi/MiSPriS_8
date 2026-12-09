from flask import Flask, jsonify
from flask_cors import CORS

from .database import db

app = Flask(__name__)
app.json.ensure_ascii = False
CORS(app)
@app.route("/health", methods=["GET"])
def health():
    return jsonify({
        "service": "bom-technology",
        "status": "ok"
    }), 200
app.config.from_pyfile("config.py")
db.init_app(app)

# Существующие модели подсистемы BOM.
from .models.product import Product
from .models.product_classifier import ProductClassifier
from .models.bom_position import BOMPosition
from .models.bom_change import BOMChange
from .models.unit import Unit

# Модели маршрутной технологии. Импорт необходим до db.create_all().
from .models.product_operation import ProductOperation, PurchasePosition, RoutePosition
from .models.input_resource_position import InputResourcePosition
from .models.work_center import WorkCenter
from .models.operation_classifier import OperationClassifier
from .models.profession_classifier import ProfessionClassifier
from .models.tool_requirement import ToolRequirement

from .bom_routes import bom_bp
from .technology_routes import technology_bp

from .models.order_configuration import (
    Organization, ProductConfigurationRole, Enumeration, EnumerationValue,
    ConfigurationParameter, TemplateParameter, VariantParameterValue,
    ConstraintFunction, ConstraintFunctionArgument, FunctionCall,
    FunctionActualArgument, ProductConstraint, CustomerOrder, OrderPosition,
)

from .order_configuration_routes import orders_config_bp

app.register_blueprint(bom_bp)
app.register_blueprint(technology_bp)
app.register_blueprint(orders_config_bp)

from .integration_routes import integration_bp
app.register_blueprint(integration_bp)


from .assembly_routes import bp as lr4_bp
app.register_blueprint(lr4_bp)

if __name__ == "__main__":
    with app.app_context():
        # Добавляет отсутствующие таблицы подсистемы маршрутной технологии.
        # Существующие таблицы products / BOM при этом не пересоздаются.
        db.create_all()

        if not Unit.query.first():
            db.session.add_all([
                Unit(short_name="шт", name="штуки"),
                Unit(short_name="кг", name="килограммы"),
                Unit(short_name="м", name="метры"),
                Unit(short_name="т", name="тонны"),
                Unit(short_name="л", name="литры"),
                Unit(short_name="компл", name="комплекты"),
            ])
            db.session.commit()
            print("База BOM создана и заполнена единицами измерения!")

    print("BOM + маршрутные технологии запущены на http://127.0.0.1:5001")
    app.run(
    host="127.0.0.1",
    debug=False,
    threaded=True,
    port=5001
    )
