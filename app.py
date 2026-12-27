import logging
import os
from flask_bcrypt import Bcrypt
from flask import Flask, session, jsonify, request, send_from_directory, redirect, url_for
from flask_cors import CORS, cross_origin
from customer import Customers
from employee import Employee
from utility.encrypt import check_encrypted_password
from utility.totp_service import (
    build_provisioning_uri,
    generate_secret as totp_generate_secret,
    get_issuer as totp_get_issuer,
    qr_svg_data_url,
    verify_code as totp_verify_code,
)
from dotenv import load_dotenv
from utility.link import (
    attach_link_routes,
    build_service as build_link_service,
    get_service as get_link_service,
    set_service as set_link_service,
)
from utility.wire import (
    attach_wire_routes,
    build_service as build_wire_service,
    get_service as get_wire_service,
    set_service as set_wire_service,
)

load_dotenv()

_default_log_file = '/tmp/bank.log' if os.environ.get('VERCEL') else os.path.join('SystemLogs', 'bank.log')
_log_file = os.environ.get('BANK_LOG_FILE', _default_log_file)
_log_dir = os.path.dirname(_log_file)
try:
    if _log_dir:
        os.makedirs(_log_dir, exist_ok=True)
    logging.basicConfig(level=logging.INFO, filename=_log_file, filemode='a',
                        format='%(asctime)-15s - %(name)s - %(levelname)s - %(message)s', datefmt='%d-%m-%Y %H:%M:%S')
except OSError:
    logging.basicConfig(level=logging.INFO,
                        format='%(asctime)-15s - %(name)s - %(levelname)s - %(message)s', datefmt='%d-%m-%Y %H:%M:%S')
otpSet = {}

app = Flask(__name__)

app.secret_key = os.getenv('SECRET_KEY') or os.urandom(24)

_cookie_secure = os.getenv('SESSION_COOKIE_SECURE', 'true').lower() in ('1', 'true', 'yes')
_redirect_scheme = 'https' if _cookie_secure else 'http'
app.config['SESSION_COOKIE_SECURE'] = _cookie_secure
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'

CORS(app)
Bcrypt(app)


def _redirect_to(endpoint):
    return redirect(url_for(endpoint, _external=True, _scheme=_redirect_scheme))


@app.route('/', methods=['GET'])
def get_login_page_ui():  # put application's code here
    return send_from_directory('templates', 'Login.html')


@app.route('/customer_dash', methods=['GET'])
def get_customer_dash_ui():
    return send_from_directory('templates', 'customer.html')


@app.route('/admin', methods=['GET'])
def get_admin_dashboard_ui():
    return send_from_directory('templates', 'admin.html')


@app.route('/tier1', methods=['GET'])
def get_tier1_dashboard_ui():
    return send_from_directory('templates', 'tier1.html')


@app.route('/tier2', methods=['GET'])
def get_tier2_dashboard_ui():
    return send_from_directory('templates', 'tier2.html')


@app.route('/otp_page', methods=['GET'])
def get_verifyotp_dashboard_ui():
    return send_from_directory('templates', 'OtpAuthentication.html')


@app.route('/health', methods=['GET'])
def health_check():
    import customer as customer_module
    import employee as employee_module

    return jsonify({
        'status': 'ok',
        'db_configured': bool(os.getenv('DB_HOST')),
        'customer_db_connected': customer_module.db is not None,
        'employee_db_connected': employee_module.db is not None,
        'customer_db_error': customer_module._db_init_error,
        'employee_db_error': employee_module._db_init_error,
        'otp_provider': 'totp',
        'totp_issuer': totp_get_issuer(),
        'secrets_configured': {
            'SECRET_KEY': bool(os.getenv('SECRET_KEY')),
            'RECEIPT_SECRET': bool(os.getenv('RECEIPT_SECRET')),
            'SSN_SALT': bool(os.getenv('SSN_SALT')),
            'LINK_CHALLENGE_SECRET': bool(os.getenv('LINK_CHALLENGE_SECRET')),
        },
    }), 200


###############                   HANDLE FOR NEW REGISTER CUSTOMER             ###############
@app.route('/registerCustomer', methods=['POST'])
@cross_origin()
def registerCustomer():
    values = request.get_json()
    logging.debug('Data @registerCustomer' + str(values))
    # print('Data @registerCustomer', values)
    if not values:
        response = {
            'message': 'No data Found'
        }
        return jsonify(response), 400
    required = ['empid', 'userid', 'password', 'email', 'firstname', 'midname', 'lastname', 'phone', 'dob', 'ssn',
                'address']
    if not all(key in values for key in required):
        response = {
            'message': 'Some data missing'
        }
        return jsonify(response), 400
    c = Customers()
    if c.check_user_id(values['userid']):
        response = {
            'message': 'AcountID exists'
        }
        return jsonify(response), 400
    if c.check_existing_contact(values['phone']):
        response = {
            'message': 'Contact already registered'
        }
        return jsonify(response), 400
    if c.check_existing_email(values['email']):
        response = {
            'message': 'Email already registered'
        }
        return jsonify(response), 400
    if c.check_existing_ssn(values['ssn']):
        response = {
            'message': 'SSN already registered'
        }
        return jsonify(response), 400
    temp = c.create_customer_id(values['userid'], values['lastname'], values['midname'], values['firstname'],
                                values['phone'], values['email'], values['password'], values['ssn'], values['dob'], 1,
                                values['address'])
    if temp == 1 and values['empid'] != 'None':
        logging.info('New customer created: ' + values['userid'])
        response = {
            'message': 'Done'
        }
        return jsonify(response), 200

    if temp == 1:
        session[values['userid']] = values['userid']
        print('Redirecting to Customer dashboard')
        return _redirect_to('get_customer_dash_ui')

    response = {
        'message': 'Something Went wrong, Please try again later'
    }
    return jsonify(response), 400


###############                   HANDLE FOR NEW REGISTER EMPLOYEE             ###############
@app.route('/registerEmployee', methods=['POST'])
@cross_origin()
def registerEmployee():
    values = request.get_json()
    logging.debug('Data @registerEmployee' + str(values))

    if not values:
        return jsonify({'message': 'No data Found'}), 400

    required = ['userid', 'password', 'email', 'firstname', 'midname', 'lastname', 'phone', 'dob', 'ssn', 'address',
                'tier']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    emp = Employee()
    if emp.check_user_id(values['userid']):
        return jsonify({'message': 'AccountID exists'}), 400

    if emp.check_existing_contact(values['phone']):
        return jsonify({'message': 'Contact already registered'}), 400

    if emp.check_existing_email(values['email']):
        return jsonify({'message': 'Email already registered'}), 400

    if emp.check_existing_ssn(values['ssn']):
        return jsonify({'message': 'SSN already registered'}), 400

    response = {
        'message': emp.create_employee(values['userid'], values['lastname'], values['midname'],
                                       values['firstname'], values['phone'], values['email'], values['password'],
                                       values['ssn'], values['dob'], values['tier'], 1, values['address'])
    }
    return jsonify(response), 200


###############                   HANDLE FOR LOGIN (EMP + CUST)             ###############
@app.route('/login', methods=['POST'])
@cross_origin()
def login():
    values = request.get_json()
    logging.debug('Login attempt userid=%s', (values or {}).get('userid'))
    if not values:
        return jsonify({'message': 'No data found'}), 400

    required = ['userid', 'password', 'usertype']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    session.clear()
    user_class = Employee if values['usertype'] in ['admin', 'employee', 'tier1', 'tier2'] else Customers
    user = user_class()

    hashed_password = user.retrieve_hashed_password(values['userid'])
    if hashed_password and check_encrypted_password(values['password'], hashed_password):
        state = user.get_totp_state(values['userid'])
        if not state['secret']:
            secret = totp_generate_secret()
            if not user.set_totp_secret(values['userid'], secret, enabled=False):
                return jsonify({'message': 'Failed to initialize authenticator setup'}), 500
            enrollment_required = True
        else:
            enrollment_required = not state['enabled']

        # Do not grant authenticated session keys until OTP verification succeeds.
        session['pending_userid'] = values['userid']
        session['pending_usertype'] = values['usertype']
        session['pending_totp_setup'] = enrollment_required
        if values['usertype'] != 'customer':
            session['pending_emp_tier'] = user.get_employee_tier(values['userid'])
        return _redirect_to('get_verifyotp_dashboard_ui')
    else:
        return jsonify({'message': 'Invalid credentials'}), 401


@app.route('/totp-setup', methods=['GET'])
@cross_origin()
def totp_setup():
    """Return QR code enrollment data ONLY during first-time setup before TOTP is enabled."""
    userid = session.get('pending_userid')
    usertype = session.get('pending_usertype')
    if not userid or not usertype:
        return jsonify({'error': 'Session expired or invalid'}), 401

    user_class = Employee if usertype in ['admin', 'employee', 'tier1', 'tier2'] else Customers
    state = user_class().get_totp_state(userid)
    if state['enabled']:
        return jsonify({'enrollment_required': False, 'message': 'Authenticator already enrolled'}), 403
    if not state['secret']:
        return jsonify({'error': 'Authenticator setup not initialized'}), 400

    uri = build_provisioning_uri(state['secret'], userid)
    return jsonify({
        'enrollment_required': True,
        'userid': userid,
        'issuer': totp_get_issuer(),
        'manual_key': state['secret'],
        'otpauth_uri': uri,
        'qr_svg_data_url': qr_svg_data_url(uri),
    }), 200


@app.route('/verify-otp', methods=['POST'])
@cross_origin()
def verify_otp():
    logging.debug("Session at start of verify-otp: pending_userid=%s", session.get('pending_userid'))

    userid = session.get('pending_userid')
    usertype = session.get('pending_usertype')

    if not userid or not usertype:
        return jsonify({"error": "Session expired or invalid"}), 401

    values = request.get_json()
    otp_code = (values or {}).get('otp_code')
    if not otp_code:
        return jsonify({"error": "OTP code is required"}), 400

    user_class = Employee if usertype in ['admin', 'employee', 'tier1', 'tier2'] else Customers
    user = user_class()
    state = user.get_totp_state(userid)
    if not state['secret']:
        return jsonify({"error": "Authenticator not configured for this user"}), 400

    ok, matched_step = totp_verify_code(
        state['secret'], otp_code, last_used_step=state['last_step']
    )
    if not ok or matched_step is None:
        return jsonify({"error": "Invalid or expired OTP"}), 401

    if not user.mark_totp_verified(userid, matched_step):
        return jsonify({"error": "OTP code already used"}), 401

    pending_tier = session.pop('pending_emp_tier', 1)
    session.pop('pending_userid', None)
    session.pop('pending_usertype', None)
    session.pop('pending_totp_setup', None)
    session['userid'] = userid
    session['usertype'] = usertype
    session['mfa_verified'] = True
    if usertype != 'customer':
        session['emp_tier'] = pending_tier

    if usertype == 'customer':
        redirect_url = 'get_customer_dash_ui'
    else:
        redirect_url = f'get_tier{session.get("emp_tier", 1)}_dashboard_ui'
        if usertype == 'admin':
            redirect_url = 'get_admin_dashboard_ui'
    return _redirect_to(redirect_url)


@app.route('/OTPAccess', methods=['POST'])
@cross_origin()
def otp_access():
    values = request.get_json()
    if not values:
        return jsonify({'message': 'No data Found'}), 400

    required = ['userid', 'otp']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    user = Customers() if values.get('requester', '') == 'Customer' else Employee()
    state = user.get_totp_state(values['userid'])
    if not state['secret'] or not state['enabled']:
        return jsonify({'message': 'Authenticator not enrolled for this user'}), 400

    ok, matched_step = totp_verify_code(
        state['secret'], values['otp'], last_used_step=state['last_step']
    )
    if not ok or matched_step is None:
        return jsonify({'message': 'Invalid OTP'}), 401
    if not user.mark_totp_verified(values['userid'], matched_step):
        return jsonify({'message': 'OTP code already used'}), 401
    return jsonify({'message': 'verified'}), 200


###############                 HANDLE FOR FILL CUSTOMER DASH               ###############
@app.route('/loadCustomer', methods=['POST', 'GET'])
@cross_origin()
def get_customer_data():
    # Verify that a customer is logged in and the session contains the necessary data
    if 'userid' not in session or session.get('usertype') != 'customer':
        logging.warning('Attempt to access customer data without proper authorization or session data is missing')
        return jsonify({'message': 'Unauthorized access or session expired'}), 401

    customer_id = session['userid']
    c = Customers()
    try:
        response = {
            'Accounts': c.get_all_account(customer_id),
            'Info': c.get_customer_details(customer_id),
            'FundsRequests': c.get_funds_requests(customer_id),
            'LinkedAccounts': _link_snapshot(customer_id, actor=customer_id, actor_type='customer'),
            'Wires': _wire_snapshot(customer_id, actor=customer_id, actor_type='customer'),
        }
        return jsonify(response), 200
    except Exception as e:
        logging.error(f"Failed to retrieve customer data for {customer_id}: {str(e)}")
        return jsonify({'message': 'Failed to retrieve data', 'error': str(e)}), 500


###############                 HANDLE FOR FILL EMPLOYEE DASH               ###############
@app.route('/loadEmployee', methods=['GET', 'POST'])
@cross_origin()
def get_employee_data():
    # Verify that an employee is logged in and the session contains the necessary data
    if 'userid' not in session or session.get('usertype') not in ['admin', 'employee', 'tier1', 'tier2']:
        logging.warning('Attempt to access employee data without proper authorization or session data is missing')
        return jsonify({'message': 'Unauthorized access or session expired'}), 401

    employee_id = session['userid']
    usertype = session.get('usertype')
    emp_tier = session.get('emp_tier', 1)  # Default tier to 1 if not specified
    e = Employee()

    try:
        response = {
            'Info': e.get_employee_details(employee_id),
            'FundsRequests': e.fund_transfer_requests(employee_id),
            'UpdateInfo': e.update_info_request_list(employee_id)
        }
        return jsonify(response), 200
    except Exception as e:
        logging.error(f"Failed to retrieve employee data for {employee_id}: {str(e)}")
        return jsonify({'message': 'Failed to retrieve data', 'error': str(e)}), 500


###############                 HANDLE to OPEN NEW ACCOUNT              ###############
@app.route('/openNewAccount', methods=['POST'])
@cross_origin()
def open_new_account():
    # Ensure the user is logged in
    if 'userid' not in session or 'usertype' not in session:
        logging.warning('Unauthorized attempt to access openNewAccount')
        return _redirect_to('get_login_page_ui')

    values = request.get_json()
    logging.debug(f'Data @openNewAccount: {values}')

    if not values:
        logging.error('No data received for new account creation')
        return jsonify({'message': 'No data Found'}), 400

    required_fields = ['userid', 'customer_id', 'account_type']
    if not all(field in values for field in required_fields):
        logging.error('Required data missing for new account creation')
        return jsonify({'message': 'Some data missing'}), 400

    # Verify that the user initiating the request matches the session user
    if values['userid'] != session['userid']:
        logging.warning(f"Session user ID {session['userid']} does not match request user ID {values['userid']}")
        return jsonify({'message': 'User ID mismatch'}), 401

    customer = Customers()
    # Allow customers to open accounts but ensure that account type is valid
    if session['usertype'] in ['customer', 'employee', 'admin']:
        try:
            response_message = customer.open_account(values['customer_id'], values['account_type'])
            logging.info(f"New account opened: {response_message}")
            return jsonify({'message': response_message}), 200
        except Exception as e:
            logging.error(f"Failed to open new account for {values['customer_id']} due to {str(e)}")
            return jsonify({'message': 'Failed to open new account', 'error': str(e)}), 500
    else:
        logging.warning(
            f"User {session['userid']} with usertype {session['usertype']} unauthorized to open new accounts")
        return jsonify({'message': 'Unauthorized to open new accounts'}), 403


###############                HANDLE FOR FUND TRASNFER            ###############
@app.route('/fundTransfer', methods=['POST'])
@cross_origin()
def fund_transfers():
    if 'userid' not in session:
        logging.warning('Attempt to access fundTransfer without login')
        return _redirect_to('get_login_page_ui')

    values = request.get_json()
    logging.debug(f'Data @fundTransfer: {values}')

    if not values:
        return jsonify({'message': 'No data Found'}), 400

    required_fields = ['userid', 'fromAccount', 'toAccount', 'amount']
    if not all(field in values for field in required_fields):
        return jsonify({'message': 'Some data missing'}), 400

    if values['userid'] != session['userid']:
        logging.warning(f"Session user ID does not match request user ID.")
        return jsonify({'message': 'User ID mismatch'}), 401

    values['fromAccount'] = int(values['fromAccount'])
    values['toAccount'] = int(values['toAccount'])
    values['amount'] = float(values['amount'])

    if values['amount'] < 0:
        return jsonify({'message': 'Enter a valid amount'}), 200

    employee = Employee()
    transaction_message = employee.add_transaction(values['fromAccount'], values['toAccount'], values['amount'])
    return jsonify({'message': transaction_message}), 200


###############                HANDLE TO REQUEST FUNDS           ###############
@app.route('/requestFunds', methods=['POST'])
@cross_origin()
def request_funds():
    if 'userid' not in session:
        logging.warning('User not logged in - requestFunds')
        return _redirect_to('get_login_page_ui')

    values = request.get_json()
    logging.debug(f'Data @requestFunds: {values}')

    required = ['userid', 'fromAccount', 'toAccount', 'amount']
    if not values or not all(key in values for key in required):
        return jsonify({'message': 'Some data missing or invalid'}), 400

    if float(values.get('amount', 0)) < 0:
        return jsonify({'message': 'Enter a valid amount'}), 400

    if values['userid'] != session['userid']:
        return jsonify({'message': 'User ID mismatch'}), 401

    customer = Customers()
    response = customer.fund_request(values['fromAccount'], values['toAccount'], values['amount'])
    return jsonify({'message': response}), 200


###############                HANDLE TO DEPOSIT MONEY            ###############
@app.route('/depositAmount', methods=['POST'])
@cross_origin()
def deposit_fund():
    if 'userid' not in session:
        logging.warning('User not logged in - depositAmount')
        return _redirect_to('get_login_page_ui')

    values = request.get_json()
    logging.debug(f'Data @depositAmount: {values}')

    required = ['userid', 'account', 'amount']
    if not values or not all(key in values for key in required):
        return jsonify({'message': 'Some data missing or invalid'}), 400

    if float(values.get('amount', 0)) < 0:
        return jsonify({'message': 'Enter a valid amount'}), 400

    if values['userid'] != session['userid']:
        return jsonify({'message': 'User ID mismatch'}), 401

    employee = Employee()
    response = employee.add_transaction_deposit(values['account'], values['amount'])
    return jsonify({'message': response}), 200


###############                HANDLE TO WITHDRAW MONEY            ###############
@app.route('/withdrawAmount', methods=['POST'])
@cross_origin()
def withdraw_fund():
    if 'userid' not in session:
        logging.warning('User not logged in - withdrawAmount')
        return _redirect_to('get_login_page_ui')

    values = request.get_json()
    logging.debug(f'Data @withdrawAmount: {values}')

    required = ['userid', 'account', 'amount']
    if not values or not all(key in values for key in required):
        return jsonify({'message': 'Some data missing or invalid'}), 400

    if float(values.get('amount', 0)) < 0:
        return jsonify({'message': 'Enter a valid amount'}), 400

    if values['userid'] != session['userid']:
        return jsonify({'message': 'User ID mismatch'}), 401

    customer = Customers()
    response = customer.debit_request(values['account'], values['amount'])
    return jsonify({'message': response}), 200


###############            HANDLE TO APPROVE FUND'S REQUEST By CUSTOMER          ###############
@app.route('/approveRequest', methods=['POST'])
@cross_origin()
def approve_request():
    values = request.get_json()
    logging.debug('Data @approveRequest' + str(values))
    if not values:
        return jsonify({'message': 'No data Found'}), 400

    required = ['customer_id', 'transaction_no']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    if session.get('usertype') == 'customer' and session.get('userid') == values['customer_id']:
        c = Customers()
        if not c.owns_pending_transaction(session['userid'], values['transaction_no']):
            logging.warning(
                'Unauthorized transaction access - ApproveRequest user=%s txn=%s',
                session['userid'], values['transaction_no']
            )
            return jsonify({'message': 'Unauthorized or invalid transaction'}), 403

        emp = Employee()
        amount = emp.get_amount_of_transaction(values['transaction_no'])

        if amount == 'None':
            return jsonify({'message': 'Wrong Transaction number'}), 400

        if amount > 1000:
            response = {
                'message': emp.transfer_transaction_to_tier2(values['transaction_no'])
            }
            return jsonify(response), 200

        from_account = emp.get_fromAccount_of_transaction(int(values['transaction_no']))
        to_account = emp.get_toAccount_of_transaction(int(values['transaction_no']))
        amount = emp.get_amount_of_transaction(int(values['transaction_no']))
        status = emp.get_transaction_status(int(values['transaction_no']))

        if from_account != -1 and to_account != -1 and amount != -1 and status != 0:
            response = {
                'message': c.fund_transfers(from_account, to_account, amount, int(values['transaction_no']))
            }
            return jsonify(response), 200
        else:
            return jsonify({'message': 'Invalid transaction details'}), 400
    else:
        logging.warning('Not logged In or Unauthorized Access - ApproveRequest')
        return _redirect_to('get_login_page_ui')


###############            HANDLE TO APPROVE FUND'S REQUEST By EMPLOYEE (not Tier1)         ###############
@app.route('/approveRequestEmp', methods=['POST'])
@cross_origin()
def approve_request_employee():
    values = request.get_json()
    logging.debug('Data @approveRequestEmp' + str(values))

    if not values:
        return jsonify({'message': 'No data Found'}), 400

    required = ['userid', 'transaction_no']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    if 'userid' not in session or session['userid'] != values['userid']:
        logging.warning('Not logged In - ApproveRequestEmp')
        return _redirect_to('get_login_page_ui')

    if session.get('usertype') not in ['admin', 'employee', 'tier1', 'tier2']:
        logging.warning(
            f"Unauthorized approveRequestEmp attempt by {session.get('userid')} ({session.get('usertype')})"
        )
        return jsonify({'message': 'Unauthorized access'}), 403

    emp = Employee()
    tier = emp.get_employee_tier(values['userid'])
    if tier == "None" or tier is None:
        logging.warning(f"Non-employee {values['userid']} attempted approveRequestEmp")
        return jsonify({'message': 'Unauthorized access'}), 403

    amount = emp.get_amount_of_transaction(values['transaction_no'])

    if amount is None:
        return jsonify({'message': 'Wrong Transaction number'}), 404

    from_account = emp.get_fromAccount_of_transaction(values['transaction_no'])
    to_account = emp.get_toAccount_of_transaction(values['transaction_no'])
    status = emp.get_transaction_status(values['transaction_no'])

    if from_account != -1 and to_account != -1 and amount != -1 and status != 0:
        c = Customers()
        result = c.fund_transfers(from_account, to_account, amount, int(values['transaction_no']))
        return jsonify({'message': result}), 200
    else:
        return jsonify({'message': 'Invalid transaction_no'}), 400


###############                HANDLE TO deny FUND TRANSFER REQUEST           ###############
@app.route('/denyRequest', methods=['POST'])
@cross_origin()
def deny_request():
    values = request.get_json()
    logging.debug('Data @denyRequest' + str(values))
    if not values:
        response = {
            'message': 'No data Found'
        }
        return jsonify(response), 400

    required = ['userid', 'transaction_no']
    if not all(key in values for key in required):
        response = {
            'message': 'Some data missing'
        }
        return jsonify(response), 400

    if 'userid' not in session or session.get('userid') != values['userid']:
        logging.warning('Not logged In or Unauthorized Access - denyRequest')
        return _redirect_to('get_login_page_ui')

    usertype = session.get('usertype')
    if usertype == 'customer':
        c = Customers()
        result = c.deny_funds_requested(values['transaction_no'], session['userid'])
        if result != 'Request Cancelled':
            status = 403 if result == 'Unauthorized or invalid transaction' else 500
            logging.warning(
                'DenyRequest rejected user=%s txn=%s result=%s',
                session['userid'], values['transaction_no'], result
            )
            return jsonify({'message': result}), status
        return jsonify({'message': result}), 200

    if usertype in ['admin', 'employee', 'tier1', 'tier2']:
        emp = Employee()
        result = emp.deny_funds_requested(session['userid'], values['transaction_no'])
        if result != 'Request Cancelled':
            status = 403 if result == 'Not authorized to GET/Approve transactions' else 500
            logging.warning(
                'DenyRequest rejected user=%s txn=%s result=%s',
                session['userid'], values['transaction_no'], result
            )
            return jsonify({'message': result}), status
        return jsonify({'message': result}), 200

    return jsonify({'message': 'Unauthorized access'}), 403


###############                HANDLE TO GET TRANSACTION HISTORY            ###############
@app.route('/getTransactionHistory', methods=['POST', 'GET'])
@cross_origin()
def get_transaction_history():
    values = request.get_json()
    logging.debug('Data @getTransactionHistory: ' + str(values))

    if not values:
        return jsonify({'message': 'No data Found'}), 400

    required = ['userid', 'account_no']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    # Ensure the user is logged in and the session matches the request for customer type
    if 'userid' not in session or session.get('userid') != values['userid']:
        logging.warning('Unauthorized access or session mismatch - getTransactionHistory')
        return jsonify({'message': 'Unauthorized access or session mismatch'}), 403

    # Ensure that only customers can access their transaction history
    if session.get('usertype') != 'customer':
        logging.warning('Insufficient permissions to fetch transaction history')
        return jsonify({'message': 'Insufficient permissions'}), 403

    try:
        customer = Customers()
        transactions = customer.get_transaction_history(values['account_no'])
        return jsonify({'transactions': transactions}), 200
    except Exception as e:
        logging.error(f"Error fetching transaction history for customer: {str(e)}")
        return jsonify({'message': 'Failed to retrieve transaction history', 'error': str(e)}), 500


###############              HANDLE FOR GET CHEQUE (BY CUSTOMER/BANK)             ###############
@app.route('/getCashierCheque', methods=['POST'])
@cross_origin()
def make_cashier_cheque():
    values = request.get_json()
    logging.debug('Data @getCashierCheque' + str(values))

    if not values:
        return jsonify({'message': 'No data Found'}), 400

    required = ['userid', 'to_account', 'from_account', 'amount']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    if float(values['amount']) < 0:
        return jsonify({'message': 'Enter a valid amount'}), 400

    # Validate if the user in the request is the same as the one logged in and check session expiration
    if 'userid' in session and session['userid'] == values['userid']:
        c = Customers()
        try:
            response = c.make_cashier_check(values['userid'], values['to_account'],
                                            values['from_account'], values['amount'])
            return jsonify({'message': response}), 200
        except Exception as e:
            logging.error(f"Failed to process cashier check: {str(e)}")
            return jsonify({'message': 'Failed to process request', 'error': str(e)}), 500
    else:
        logging.warning('Not logged In - getCashierCheque')
        return _redirect_to('get_login_page_ui')


###############            HANDLE FOR DEPOSIT CHEQUE (BY CUSTOMER/BANK)          ###############
@app.route('/depositCheck', methods=['POST'])
@cross_origin()
def deposit_cheque():
    values = request.get_json()
    logging.debug('Data @depositCheck' + str(values))
    if not values:
        return jsonify({'message': 'No data Found'}), 400

    required = ['userid', 'cheque_no']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    # Ensure that the session is valid for the requested operation
    if 'userid' in session and session.get('usertype') == 'customer' and session['userid'] == values['userid']:
        c = Customers()
        response = {
            'message': c.deposit_check(values['userid'], values['cheque_no'])
        }
        return jsonify(response), 200
    else:
        logging.warning('Not logged in or session/user mismatch - depositCheck')
        return _redirect_to('get_login_page_ui')


###############         HANDLE FOR GET  ISSUED CHEQUE'S LIST (BY CUSTOMER)           ###############
@app.route('/getChequeList', methods=['POST', 'GET'])
@cross_origin()
def get_cheque_list():
    values = request.get_json()
    logging.debug('Data @getChequeList' + str(values))
    if not values:
        return jsonify({'message': 'No data Found'}), 400

    required = ['userid']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    # Ensure that the session is valid for the requested operation
    if 'userid' in session and session.get('usertype') == 'customer' and session['userid'] == values['userid']:
        c = Customers()
        response = {'message': c.get_cheque_list(values['userid'])}
        return jsonify(response), 200
    else:
        logging.warning('Not logged in or session/user mismatch - getChequeList')
        return _redirect_to('get_login_page_ui')


###############                         HANDLE FOR MAKE APPOINTMENT (BY CUSTOMER)                    ###############
@app.route('/makeAppointment', methods=['POST'])
@cross_origin()
def make_appointment():
    # Check if user is logged in
    if 'userid' not in session or 'usertype' not in session:
        logging.warning('Unauthorized attempt to access makeAppointment')
        return _redirect_to('get_login_page_ui')

    values = request.get_json()
    logging.debug('Data @makeAppointment: ' + str(values))

    if not values:
        logging.error('No data received for making an appointment')
        return jsonify({'message': 'No data found'}), 400

    required = ['customer_id', 'time']
    if not all(key in values for key in required):
        logging.error('Required data missing for making an appointment')
        return jsonify({'message': 'Some data missing'}), 400

    # Validate that the session user is the same as the customer ID provided (if usertype is customer)
    if session.get('usertype') == 'customer' and session['userid'] != values['customer_id']:
        logging.warning(f"Session user ID {session['userid']} does not match request user ID {values['customer_id']}")
        return jsonify({'message': 'User ID mismatch'}), 401

    try:
        c = Customers()
        appointment_response = c.make_appointment(values['customer_id'], values['time'])
        logging.info(f"Appointment made successfully for customer {values['customer_id']}")
        return jsonify({'message': appointment_response}), 200
    except Exception as e:
        logging.error(f"Failed to make appointment for {values['customer_id']}: {str(e)}")
        return jsonify({'message': 'Failed to make appointment', 'error': str(e)}), 500


###############                HANDLE TO GET APPOINTMENT LIST (BY CUSTOMER)                 ###############
@app.route('/getAppointmentList', methods=['POST', 'GET'])
@cross_origin()
def get_appointment_list():
    # Verify that a user is logged in and has the appropriate permissions
    if 'userid' not in session or 'usertype' not in session:
        logging.warning('Unauthorized access attempt to get appointment data')
        return _redirect_to('get_login_page_ui')

    values = request.get_json()
    logging.debug('Data @getAppointmentList: ' + str(values))
    if not values:
        logging.error('No data received to fetch appointments')
        return jsonify({'message': 'No data found'}), 400

    required = ['customer_id']
    if not all(key in values for key in required):
        logging.error('Required data missing to fetch appointments')
        return jsonify({'message': 'Some data missing'}), 400

    # Ensure that the session user is the same as the customer ID provided (if usertype is customer)
    if session.get('usertype') == 'customer' and session['userid'] != values['customer_id']:
        logging.warning(f"Session user ID {session['userid']} does not match request user ID {values['customer_id']}")
        return jsonify({'message': 'User ID mismatch'}), 401

    try:
        c = Customers()
        appointment_list = c.get_appointment(values['customer_id'])
        if appointment_list:
            return jsonify({'message': appointment_list}), 200
        else:
            logging.info(f"No appointments found for customer {values['customer_id']}")
            return jsonify({'message': 'No appointments found'}), 404
    except Exception as e:
        logging.error(f"Failed to retrieve appointments for {values['customer_id']}: {str(e)}")
        return jsonify({'message': 'Failed to retrieve appointments', 'error': str(e)}), 500


###############                HANDLE TO REQUEST UPDATE INFO BY CUSTOMER                 ###############
@app.route('/updateInfo', methods=['POST'])
@cross_origin()
def update_info():
    # Check for valid session and user type
    if 'userid' not in session or 'usertype' not in session:
        logging.warning('Unauthorized access attempt to update info')
        return _redirect_to('get_login_page_ui')

    values = request.get_json()
    logging.debug('Data @updateInfo: ' + str(values))
    if not values:
        return jsonify({'message': 'No data found'}), 400

    required = ['userid', 'email', 'contact_no', 'address', 'requester']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    # Check if the session user ID matches the requested user ID
    if session['userid'] != values['userid']:
        logging.warning(f"Session user ID {session['userid']} does not match request user ID {values['userid']}")
        return jsonify({'message': 'Unauthorized operation: User ID mismatch'}), 401

    try:
        c = Customers()
        result = c.update_info_reqest(values['requester'], values['userid'], values['email'],
                                      values['contact_no'], values['address'])
        return jsonify({'message': result}), 200
    except Exception as e:
        logging.error(f"Failed to update customer info for {values['userid']}: {str(e)}")
        return jsonify({'message': 'Failed to update customer info', 'error': str(e)}), 500


###############                HANDLE TO APPROVE UPDATE INFO (BY BANK)                 ###############
@app.route('/approveUpdateInfo', methods=['POST'])
@cross_origin()
def approve_update_info():
    if 'userid' not in session or 'usertype' not in session:
        logging.warning('Attempt to access approveUpdateInfo without proper session')
        return _redirect_to('get_login_page_ui')

    values = request.get_json()
    logging.debug('Data @approveUpdateInfo: ' + str(values))
    if not values:
        return jsonify({'message': 'No data found'}), 400

    required = ['userid', 'update_req_no']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    # Check if the session user ID matches the requested user ID for security reasons
    if session['userid'] != values['userid']:
        logging.warning(f"User session mismatch: {session['userid']} vs {values['userid']}")
        return jsonify({'message': 'Unauthorized operation: User ID mismatch'}), 401

    try:
        emp = Employee()
        if session.get('usertype') in ['admin', 'employee', 'tier1', 'tier2'] and session.get(
                'emp_tier', 1) >= 2:
            result = emp.approve_update_info(values['userid'], values['update_req_no'])
            return jsonify({'message': result}), 200
        else:
            logging.warning(f"Insufficient permissions for user {session['userid']} to approve update info")
            return jsonify({'message': 'Insufficient permissions'}), 403
    except Exception as e:
        logging.error(f"Error approving update info: {str(e)}")
        return jsonify({'message': 'Failed to approve update info', 'error': str(e)}), 500


###############                HANDLE TO deny UPDATE INFO (BY BANK)                 ###############
@app.route('/denyUpdateInfo', methods=['POST'])
@cross_origin()
def deny_update_info():
    values = request.get_json()
    logging.debug('Data @denyUpdateInfo' + str(values))

    if not values:
        return jsonify({'message': 'No data found'}), 400

    required = ['userid', 'update_req_no']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    if 'userid' not in session or 'usertype' not in session:
        logging.warning('Unauthorized access attempt or session expired')
        return _redirect_to('get_login_page_ui')

    if session.get('usertype') not in ['admin', 'employee', 'tier1', 'tier2'] or session.get(
            'emp_tier', 1) < 2:
        logging.warning(f"Insufficient permissions to deny update info: {session.get('userid')}")
        return jsonify({'message': 'Insufficient permissions'}), 403

    try:
        emp = Employee()
        response = {
            'message': emp.deny_update_info(values['userid'], values['update_req_no'])
        }
        return jsonify(response), 200
    except Exception as e:
        logging.error(f"Error processing deny update request for {values['userid']}: {str(e)}")
        return jsonify({'message': 'Error processing request', 'error': str(e)}), 500


###############                 HANDLE TO GET WHOLE CUSTOMER INFO (FOR BANK)               ###############
@app.route('/getCustomer', methods=['POST', 'GET'])
@cross_origin()
def get_customer():
    if 'userid' not in session or 'usertype' not in session:
        logging.warning('Unauthorized access attempt to get customer data')
        return _redirect_to('get_login_page_ui')

    values = request.get_json()
    logging.debug('Data @getCustomer' + str(values))
    if not values:
        return jsonify({'message': 'No data found'}), 400

    required = ['userid', 'customer_id']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    # Allow Tier 1 and Tier 2 employees access, not admins
    if session['usertype'] in ['tier1', 'tier2', 'employee']:
        try:
            c = Customers()
            response = {
                'Accounts': c.get_all_account(values['customer_id']),
                'Info': c.get_customer_details(values['customer_id']),
                'LinkedAccounts': _link_snapshot(
                    values['customer_id'], actor=session['userid'], actor_type=session.get('usertype') or 'employee',
                ),
                'Wires': _wire_snapshot(
                    values['customer_id'], actor=session['userid'], actor_type=session.get('usertype') or 'employee',
                ),
            }
            return jsonify(response), 200
        except Exception as e:
            logging.error(f"Failed to retrieve customer data for {values['customer_id']}: {str(e)}")
            return jsonify({'message': 'Failed to retrieve data', 'error': str(e)}), 500
    else:
        logging.warning(
            f'User {session["userid"]} with usertype {session["usertype"]} attempted to access customer data without proper authorization.')
        return jsonify({'message': 'Unauthorized to access customer data'}), 403


###############                 HANDLE TO GET WHOLE EMPLOYEE INFO (FOR BANK)               ###############
@app.route('/getEmployee', methods=['POST', 'GET'])
@cross_origin()
def get_employee():
    values = request.get_json()
    logging.debug('Data @getEmployee: ' + str(values))

    if not values:
        return jsonify({'message': 'No data found'}), 400

    required = ['userid', 'emp_id']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    # Check session for necessary data
    if 'userid' not in session or session.get('userid') != values['userid']:
        logging.warning('Unauthorized access attempt or session mismatch')
        return jsonify({'error': 'Unauthorized or invalid session'}), 401

    # Additional security: Verify user role
    if session.get('usertype') not in ['admin', 'employee']:
        logging.warning(f"Insufficient permissions for user {session.get('userid')}")
        return jsonify({'message': 'Insufficient permissions'}), 403

    emp = Employee()
    try:
        employee_info = emp.get_employee_details(values['emp_id'])
        if employee_info:
            return jsonify({'Info': employee_info}), 200
        else:
            logging.info(f"Employee with ID {values['emp_id']} not found")
            return jsonify({'message': 'Employee not found'}), 404
    except Exception as e:
        logging.error(f"Error retrieving employee details for {values['emp_id']}: {str(e)}")
        return jsonify({'message': 'Internal server error', 'error': str(e)}), 500


###############                 HANDLE TO MODIFY CUSTOMER ACCOUNT (FOR BANK-ADMIN)               ###############
@app.route('/modifyCustomer', methods=['POST'])
@cross_origin()
def modify_customer():
    values = request.get_json()
    logging.debug('Data @modifyCustomer: ' + str(values))

    # Ensure user is logged in and check for necessary session variables
    if 'userid' not in session or 'usertype' not in session:
        logging.warning('Unauthorized attempt to access modifyCustomer due to missing session data')
        return _redirect_to('get_login_page_ui')

    # Check if the session user's type is appropriate to modify customer details
    if session['usertype'] not in ['admin', 'employee', 'tier1', 'tier2']:
        logging.warning(
            f'User {session["userid"]} with usertype {session["usertype"]} unauthorized to modify customer data')
        return jsonify({'message': 'Unauthorized to modify customer data'}), 403

    # Ensure all required data fields are present in the request
    required = ['customer_id', 'last_name', 'middle_name', 'first_name', 'contact_no',
                'email_id', 'ssn', 'dob', 'address']
    if not all(key in values for key in required):
        logging.error('Missing necessary data to modify customer information')
        return jsonify({'message': 'Some data missing'}), 400

    # Ensure the user making the request is either modifying their own data or is an admin
    if session['userid'] != values['userid'] and session['usertype'] != 'admin':
        logging.warning(f'Mismatch in session user ID {session["userid"]} and request user ID {values["userid"]}')
        return jsonify({'message': 'User ID mismatch or insufficient privileges'}), 403

    # Perform the update operation
    c = Customers()
    try:
        success_message = c.update_account_info(values['customer_id'], values['last_name'],
                                                values['middle_name'], values['first_name'], values['contact_no'],
                                                values['email_id'], values['ssn'], values['dob'], values['address'])
        logging.info(f'Successfully updated customer {values["customer_id"]} data by user {session["userid"]}')
        return jsonify({'message': success_message}), 200
    except Exception as e:
        logging.error(f"Failed to update customer data for {values['customer_id']}: {str(e)}")
        return jsonify({'message': 'Failed to update customer info', 'error': str(e)}), 500


###############                 HANDLE TO MODIFY EMPLOYEE ACCOUNT (FOR BANK-ADMIN)               ###############
@app.route('/modifyEmployee', methods=['POST'])
@cross_origin()
def modify_employee():
    # First, verify session presence and user permissions
    if 'userid' not in session or 'usertype' not in session or session.get('usertype') not in ['admin', 'employee']:
        logging.warning('Unauthorized access attempt to modify employee details')
        return _redirect_to('get_login_page_ui')

    values = request.get_json()
    logging.debug('Data @modifyEmployee' + str(values))
    if not values:
        return jsonify({'message': 'No data found'}), 400

    required = ['userid', 'emp_id', 'last_name', 'middle_name', 'first_name', 'contact_no', 'email_id',
                'ssn', 'dob', 'address', 'tier']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    # Verify that the user making the request is the same as the logged-in user or an admin
    if session['userid'] != values['userid'] and session.get('emp_tier', 1) < 3:
        logging.warning(f"User {session['userid']} attempted to modify another employee's data without proper "
                        f"permissions")
        return jsonify({'message': 'Unauthorized modification attempt'}), 403

    emp = Employee()
    try:
        result = emp.update_account_info(values['emp_id'], values['last_name'], values['middle_name'],
                                         values['first_name'], values['contact_no'], values['email_id'],
                                         values['ssn'], values['dob'], values['address'], values['tier'])
        return jsonify({'message': result}), 200
    except Exception as e:
        logging.error(f"Error updating employee data for {values['emp_id']}: {str(e)}")
        return jsonify({'message': 'Failed to update employee info', 'error': str(e)}), 500


###############                 HANDLE TO DEACTIVATE ACCOUNT (FOR BANK)               ###############
@app.route('/deactivateAccount', methods=['POST'])
@cross_origin()
def deactivate_account():
    # Check if the user is logged in
    if 'userid' not in session or 'usertype' not in session:
        logging.warning('Attempt to access deactivateAccount without login')
        return _redirect_to('get_login_page_ui')

    values = request.get_json()
    logging.debug(f'Data @deactivateAccount: {values}')

    if not values:
        return jsonify({'message': 'No data found'}), 400

    required_fields = ['userid', 'account_no']
    if not all(field in values for field in required_fields):
        return jsonify({'message': 'Some data missing'}), 400

    # Ensure that the session user ID matches the requested user ID for security reasons
    if session['userid'] != values['userid']:
        logging.warning(f"User session mismatch or unauthorized access attempt by {session['userid']}")
        return jsonify({'message': 'Unauthorized operation: User ID mismatch'}), 401

    # Restrict the operation to tier2 employees
    if session['usertype'] != 'tier2':
        logging.warning(f"User {session['userid']} with usertype {session['usertype']} attempted unauthorized access")
        return jsonify({'message': 'Insufficient permissions: Only tier2 employees may deactivate accounts'}), 403

    try:
        emp = Employee()
        result = emp.deactivate_account(values['userid'], values['account_no'])
        logging.info(f"Account {values['account_no']} deactivated by tier2 employee {session['userid']}")
        return jsonify({'message': result}), 200
    except Exception as e:
        logging.error(f"Error deactivating account: {str(e)}")
        return jsonify({'message': 'Failed to deactivate account', 'error': str(e)}), 500


###############                 HANDLE TO DEACTIVATE CUSTOMER (FOR BANK)               ###############
@app.route('/deactivateCustomer', methods=['POST'])
@cross_origin()
def deactivate_customer():
    if 'userid' not in session or 'usertype' not in session or session['usertype'] != 'tier2':
        logging.warning('Unauthorized attempt to deactivate customer')
        return jsonify({'message': 'Unauthorized access or session expired'}), 401

    values = request.get_json()
    logging.debug('Data @deactivateCustomer' + str(values))

    if not values:
        return jsonify({'message': 'No data Found'}), 400

    required = ['userid', 'customer_id']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    try:
        emp = Employee()
        response = emp.deactivate_customer(values['userid'], values['customer_id'])
        return jsonify({'message': response}), 200
    except Exception as e:
        logging.error(f"Failed to deactivate customer {values['customer_id']}: {str(e)}")
        return jsonify({'message': 'Failed to deactivate customer', 'error': str(e)}), 500


###############                 HANDLE TO UPDATE EMPLOYEE (FOR BANK)               ###############
@app.route('/updateEmployee', methods=['POST'])
@cross_origin()
def update_employee():
    if 'userid' not in session or 'usertype' not in session:
        logging.warning("Attempt to update employee without being logged in.")
        return _redirect_to('get_login_page_ui')

    values = request.get_json()
    logging.debug('Data @updateEmployee: ' + str(values))
    if not values:
        return jsonify({'message': 'No data provided'}), 400

    required_fields = ['userid', 'emp_id', 'email', 'firstname', 'midname', 'lastname', 'phone', 'dob', 'ssn',
                       'address']
    if any(field not in values for field in required_fields):
        missing = [field for field in required_fields if field not in values]
        logging.info(f"Missing fields in update request: {missing}")
        return jsonify({'message': 'Some data missing', 'missing_fields': missing}), 400

    # Authorization check: Only admins or HR can update employee details, or employees updating their own data
    if session['usertype'] not in ['admin', 'hr'] and session['userid'] != values['userid']:
        logging.error(f"Unauthorized update attempt by user {session['userid']}")
        return jsonify({'message': 'Unauthorized to update this employee'}), 403

    emp = Employee()
    try:
        result = emp.update_employee(
            emp_id=values['emp_id'],
            email=values['email'],
            firstname=values['firstname'],
            midname=values['midname'],
            lastname=values['lastname'],
            phone=values['phone'],
            dob=values['dob'],
            ssn=values['ssn'],
            address=values['address']
        )
        logging.info(f"Employee {values['emp_id']} updated successfully by user {session['userid']}")
        return jsonify({'message': 'Employee updated successfully', 'result': result}), 200
    except Exception as e:
        logging.error(f"Error updating employee data: {e}")
        return jsonify({'message': 'Failed to update employee', 'error': str(e)}), 500


###############                 HANDLE TO DEACTIVATE EMPLOYEE (FOR BANK)               ###############
@app.route('/deactivateEmployee', methods=['POST'])
@cross_origin()
def deactivate_employee():
    try:
        # Get JSON data and log it
        data = request.get_json()
        logging.debug(f"Data for deactivating employee: {data}")

        # Validate data presence and required keys
        if not data:
            return jsonify({'message': 'No data found'}), 400

        required_keys = {'userid', 'emp_id'}
        missing_keys = required_keys - set(data.keys())
        if missing_keys:
            return jsonify({'message': f"Missing required keys: {', '.join(missing_keys)}"}), 400

        # Check user login and authorization
        if 'userid' not in session:
            logging.warning('Unauthorized access attempt to deactivate employee')
            return _redirect_to('get_login_page_ui')

        if session.get('usertype') != 'admin':
            logging.warning('Unauthorized attempt by non-admin to deactivate employee')
            return jsonify({'message': 'Unauthorized: Only admins can deactivate employees'}), 403

        if 'emp_id' not in data:
            logging.error("Missing 'emp_id' in the request data")
            return jsonify({'message': "Missing 'emp_id' in the request"}), 400

        # Deactivate employee and handle success/failure
        emp = Employee()
        response = emp.deactivate_employee(session['userid'], data['emp_id'])
        return jsonify({'message': response}), 200

    except Exception as e:
        logging.error(f"Error deactivating employee: {str(e)}")
        return jsonify({'message': 'Failed to deactivate employee', 'error': str(e)}), 500


###############                HANDLE TO REQUEST OTP                 ###############
@app.route('/sendOTP', methods=['POST'])
@cross_origin()
def send_otp():
    values = request.get_json()
    logging.debug('Data @sendOTP userid=%s', (values or {}).get('userid'))

    if not values:
        return jsonify({'message': 'No data Found'}), 400

    required = ['userid']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    user = Customers() if values.get('requester', '') == 'Customer' else Employee()
    state = user.get_totp_state(values['userid'])

    if state['secret'] and state['enabled']:
        return jsonify({
            'message': 'Open your authenticator app to get your 6-digit code.',
            'mode': 'totp',
        }), 200
    if state['secret']:
        return jsonify({
            'message': 'Complete authenticator app setup on your next login first.',
            'mode': 'totp',
        }), 400
    return jsonify({'message': 'Invalid User ID or Authenticator Not Enrolled'}), 404


@app.route('/resetPassword', methods=['POST'])
@cross_origin()
def reset_password():
    values = request.get_json()
    logging.debug('Data @resetPassword userid=%s', (values or {}).get('userid'))

    if not values:
        return jsonify({'message': 'No data Found'}), 400

    required = ['userid', 'newPassword', 'otp']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    user = Customers() if values.get('requester', '') == 'Customer' else Employee()
    state = user.get_totp_state(values['userid'])

    if not state['secret'] or not state['enabled']:
        return jsonify({'message': 'Authenticator not enrolled for this user'}), 404

    ok, matched_step = totp_verify_code(
        state['secret'], values['otp'], last_used_step=state['last_step']
    )
    if not ok or matched_step is None:
        return jsonify({'message': 'OTP verification failed, cannot reset password'}), 401
    if not user.mark_totp_verified(values['userid'], matched_step):
        return jsonify({'message': 'OTP code already used, wait for next code'}), 401

    response = user.reset_fpassword(values['userid'], values['newPassword'])
    return jsonify({'message': response}), 200


###############                         HANDLE FOR LOGOUT                    ###############
@app.route('/logout', methods=['POST'])
@cross_origin()
def logout():
    values = request.get_json()
    logging.debug('Data @logout' + str(values))
    if not values:
        response = {
            'message': 'No data Found'
        }
        return jsonify(response), 400
    required = ['userid']
    if not all(key in values for key in required):
        response = {
            'message': 'Some data missing'
        }
        return jsonify(response), 400
    if session.get('userid') != values['userid']:
        return jsonify({'message': 'User ID mismatch'}), 401

    session.clear()
    return _redirect_to('get_login_page_ui')


###############                         HANDLE TO GET SYSTEM LOGS                     ###############
@app.route("/getSystemLogs", methods=['POST', 'GET'])
def get_system_logs():
    # Check if the user is logged in and has admin privileges
    if 'userid' not in session or 'usertype' not in session or session.get('usertype') != 'admin':
        logging.warning('Unauthorized attempt to access system logs')
        return _redirect_to('get_login_page_ui')

    # Retrieve and validate the incoming data
    values = request.get_json()
    logging.debug('Data @getSystemLogs: ' + str(values))
    if not values:
        return jsonify({'message': 'No data Found'}), 400

    required = ['userid']
    if not all(key in values for key in required):
        return jsonify({'message': 'Some data missing'}), 400

    # Validate that the user making the request matches the logged-in user for additional security
    if values['userid'] != session['userid']:
        logging.warning("User session mismatch or unauthorized access attempt by user ID: {}".format(session['userid']))
        return jsonify({'message': 'Unauthorized operation: User ID mismatch'}), 401

    # Construct the path to the active log file
    log_file_path = os.path.abspath(_log_file)
    logs_directory = os.path.dirname(log_file_path)
    log_file_name = os.path.basename(log_file_path)
    logging.debug(f"Attempting to send file from {log_file_path}")

    # Ensure the log file exists
    if not os.path.exists(log_file_path):
        logging.error('System log file not found')
        return jsonify({'message': 'System log file not found'}), 404

    try:
        return send_from_directory(directory=logs_directory, path=log_file_name, as_attachment=True)
    except Exception as e:
        logging.error(f'An error occurred when trying to send the log file: {str(e)}')
        return jsonify({'message': 'Failed to retrieve system logs', 'error': str(e)}), 500


def _link_accounts(userid):
    try:
        return Customers().get_all_account(userid)
    except Exception:
        return {}


def _link_debit(account, amount, remark=None):
    return Customers().debit_request(account, amount, remark=remark)


def _link_credit(account, amount, remark=None):
    return Customers().credit_request(account, amount, remark=remark)


def _link_snapshot(userid, actor=None, actor_type='customer'):
    service = get_link_service()
    if service is None:
        return {'enabled': False, 'links': [], 'movements': []}
    try:
        return service.snapshot(userid, actor=actor, actor_type=actor_type)
    except Exception:
        return {'enabled': False, 'links': [], 'movements': []}


link_service = build_link_service(
    debit_fn=_link_debit,
    credit_fn=_link_credit,
    accounts_fn=_link_accounts,
)
set_link_service(link_service)
attach_link_routes(app, link_service)


def _wire_snapshot(userid, actor=None, actor_type='customer'):
    service = get_wire_service()
    if service is None:
        return {'enabled': False, 'beneficiaries': [], 'wires': []}
    try:
        return service.snapshot(userid, actor=actor, actor_type=actor_type)
    except Exception:
        return {'enabled': False, 'beneficiaries': [], 'wires': []}


wire_service = build_wire_service(
    debit_fn=_link_debit,
    credit_fn=_link_credit,
    accounts_fn=_link_accounts,
)
set_wire_service(wire_service)
attach_wire_routes(app, wire_service)

if __name__ == '__main__':
    from argparse import ArgumentParser

    logging.debug('Banking Server has Started')
    app.run(ssl_context="adhoc", debug=True, host='0.0.0.0')
