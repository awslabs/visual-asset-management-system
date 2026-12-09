import os
from flask import Flask, Blueprint, request, redirect, url_for, make_response
import jwt as pyjwt

from handlers.auth import routes as routes_api
from common.apiRoutes import get_public_api_routes

from localMockData.mockRoles import mockRoles

vams = Blueprint('vams', __name__)

# Local-dev toggle: when enabled, the database list endpoints return a 403
# Forbidden so the frontend's permission-denied handling can be exercised
# without a real backend. Initial value from SIMULATE_DB_403 env var; can be
# flipped at runtime via GET /_test/db403/on and /_test/db403/off.
_DB_403_STATE = {'on': os.environ.get('SIMULATE_DB_403', '').lower() in ('1', 'true', 'yes')}

def _simulate_db_403():
  return _DB_403_STATE['on']

@vams.after_request
def after_request(response):
  response.headers['Access-Control-Allow-Origin'] = '*'
  response.headers['Access-Control-Allow-Methods'] = 'GET, POST, PUT, DELETE, OPTIONS'
  response.headers['Access-Control-Allow-Headers'] = '*'
  # Other headers can be added here if needed
  return response

@vams.route('/api/amplify-config', methods=['GET'])
def amplifyConfig():
  return {
    'api': 'http://localhost:8002/',
    'region': 'us-east-1',
    #'cognitoUserPoolId': 'XX-XXXX-X_abcd1234',
    #'cognitoAppClientId': '1',
    #'cognitoIdentityPoolId': 'XXXXX',
    'externalOAuthIdpURL': 'https://localhost:9031',
    'externalOAuthIdpClientId': 'clientId',
    'externalOAuthIdpScope': 'openid',
    'externalOAuthIdpScopeMfa': 'test_mfa_scope', #Remove this to remove MFA capability
    'externalOAuthIdpTokenEndpoint': '/as/token.oauth2',
    'externalOAuthIdpAuthorizationEndpoint': '/as/authorization.oauth2',
    'externalOAuthIdpDiscoveryEndpoint': '/.well-known/openid-configuration',
    'bannerHtmlMessage': 'This is a test banner.'
  }

@vams.route('/secure-config', methods=['GET'])
def secureConfig():
  return {
    'featuresEnabled': [],   # Frontend expects an array (config.featuresEnabled.includes(...))
    'bucket': 'TODO'
  }

def _allow_all_routes():
  return os.environ.get('ALLOW_ALL_ROUTES', 'true').lower() in ('1', 'true', 'yes')

@vams.route('/auth/routes/api/allowed', methods=['GET'])
def allowedApiRoutes():
  # Local-dev default: report every public API route as allowed, matching the POST /auth/routes
  # mock, so capability-gated UI renders. ALLOW_ALL_ROUTES=false reports none.
  if _allow_all_routes():
    return {
      'routes': [
        {'path': route.path, 'methods': list(route.methods), 'category': route.category}
        for route in get_public_api_routes()
      ],
      'userId': 'vams-test-user',
    }
  return {'routes': []}

@vams.route('/auth/loginProfile/<userId>', methods=['POST'])
def authLoginProfile(userId):
  return {
    "message": {
        "Items": [
            {
                "userId": "vams-test-user",
                "email": "vams-test-user@amazon.com",
            }
        ]
    }
}

@vams.route('/auth/routes', methods=['POST'])
def routes():

  # FIXME Issue with accessing header outside of route.
  access_token = request.headers['Authorization'].split()[1]
  header = pyjwt.get_unverified_header(access_token) # nosemgrep: unverified-jwt-decode -- local development server run by hand, never deployed as a server: reads the developer's own mock sign-in token
  claims = pyjwt.decode(access_token, options={ 'verify_signature': False }) # nosemgrep: unverified-jwt-decode -- local development server run by hand, never deployed as a server: reads the developer's own mock sign-in token
  print('header', header)
  print('claims', claims)

  #decode_access_token(access_token)

  routes = request.get_json()
  print(routes)

  # Local-dev default: allow every requested web route so all pages render
  # (the mock test user has no Casbin roles, which would otherwise gate every
  # page out). Set ALLOW_ALL_ROUTES=false to delegate to the real handler.
  if _allow_all_routes():
    requested = (routes or {}).get('routes', [])
    return {'allowedRoutes': requested}

  response = routes_api.lambda_handler({
    'body': request.get_json(),
    'requestContext': {
      'authorizer': { # This is what the JWT authorizer sets, I believe.
        'jwt': {
          'claims': {
            'email': [claims['email']]
          }
        }
      }
    }
  }, {})

  return response['body']

# We're not doing signature verification.
# It is generally ill-advised to use this functionality unless you clearly understand what you are doing.
# Without digital signature information, the integrity or authenticity of the claimset cannot be trusted. FYI.
#header, claims = jwt.verify_jwt(access_token, jwk.JWK.from_json(public_key), ['RS256'])
def decode_access_token(access_token):
  print('access_token', access_token)

  header = pyjwt.get_unverified_header(access_token)  # nosemgrep: unverified-jwt-decode -- local development server run by hand, never deployed as a server: reads the developer's own mock sign-in token
  claims = pyjwt.decode(access_token, options={ 'verify_signature': False })  # nosemgrep: unverified-jwt-decode -- local development server run by hand, never deployed as a server: reads the developer's own mock sign-in token
  print('header', header)
  print('claims', claims)

@vams.route('/_test/db403/<state>', methods=['GET'])
def toggle_db403(state):
  _DB_403_STATE['on'] = (state == 'on')
  return {'simulate_db_403': _DB_403_STATE['on']}

# The frontend calls apiClient.get("database") (singular); keep the plural alias too.
@vams.route('/database', methods=['GET'])
@vams.route('/databases', methods=['GET'])
def databases():
  # Simulate a permission-denied error to exercise the frontend's error display.
  if _simulate_db_403():
    return make_response({'message': 'Not Authorized'}, 403)

  access_token = request.headers['Authorization'].split('Bearer ')[1]
  decode_access_token(access_token)

  return {
    'message': {
      'Items': [{
        'databaseId': 'test'
      }]
    }
  }

@vams.route('/roles', methods=['GET', 'POST', 'PUT', 'OPTIONS'], provide_automatic_options=True)
def roles():
  # POST used for create role.
  # PUT used for update role, if mock updating role just refresh the page after you press the update button.
  # Restart API server to clear changes to the mock data for the roles. Session specific.

  global mockRoles

  if request.method == 'GET':
    return mockRoles
  elif request.method == 'POST':
    new_role = request.get_json()
    mockRoles['message']['Items'].append(new_role)
    return redirect(url_for('vams.roles'))
  elif request.method == 'PUT':
    updated_role = request.get_json()
    for index, role in enumerate(mockRoles['message']['Items']):
      if role["roleName"] == updated_role["roleName"]:
        mockRoles['message']['Items'][index] = updated_role
    return redirect(url_for('vams.roles'))

if __name__ == '__main__':
  app = Flask(__name__)
  app.secret_key = 'development'  # pragma: allowlist secret - session key of the local dev server, not a deployed secret
  app.register_blueprint(vams)
  # Local-development server only: a developer starts it by hand, and app.run runs only under __main__.
  # The file ships in the backend Lambda code asset, but no handler imports it and Flask is not installed there.
  # It listens on 127.0.0.1 only; from another machine, use an SSH tunnel (ssh -L 8002:127.0.0.1:8002 <host>).
  # nosemgrep: python.flask.security.audit.debug-enabled.debug-enabled -- local dev server run by hand and listening on 127.0.0.1 only; the debugger is for the dev loop
  app.run(debug=True, port=8002, host='127.0.0.1') # nosec B201 - local dev server run by hand under __main__, listening on 127.0.0.1 only