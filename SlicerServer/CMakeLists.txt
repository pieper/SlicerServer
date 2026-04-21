#-----------------------------------------------------------------------------
set(MODULE_NAME SlicerServer)

#-----------------------------------------------------------------------------
set(MODULE_PYTHON_SCRIPTS
  ${MODULE_NAME}.py
  ${MODULE_NAME}Lib/__init__.py
  ${MODULE_NAME}Lib/introspection.py
  ${MODULE_NAME}Lib/serializer.py
  ${MODULE_NAME}Lib/system_api.py
  ${MODULE_NAME}Lib/events.py
  ${MODULE_NAME}Lib/viewer.py
  ${MODULE_NAME}Lib/request_handler.py
  )

set(MODULE_PYTHON_RESOURCES
  Resources/Icons/${MODULE_NAME}.png
  Resources/www/index.html
  Resources/www/style.css
  Resources/www/app.js
  Resources/www/schema-form.js
  Resources/www/mrml-combo.js
  Resources/www/fourup.html
  Resources/www/fourup.css
  Resources/www/fourup.js
  )

#-----------------------------------------------------------------------------
slicerMacroBuildScriptedModule(
  NAME ${MODULE_NAME}
  SCRIPTS ${MODULE_PYTHON_SCRIPTS}
  RESOURCES ${MODULE_PYTHON_RESOURCES}
  WITH_GENERIC_TESTS
  )
