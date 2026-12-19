# app/auth/forms.py

from flask_wtf import FlaskForm
from wtforms import StringField, PasswordField, SubmitField, BooleanField, SelectField, TextAreaField, IntegerField
from wtforms.validators import DataRequired, Email, EqualTo, Optional
from wtforms.validators import Length
from website.passwords import NewPassword          # security review 2026-12-18 (L-7)
from wtforms_sqlalchemy.fields import QuerySelectField
from website.faculty.models import Program
from website.faculty.permissions import EXPERTISE_CHOICES


def program_query():
    return Program.query.order_by(Program.program_name).all()   

class VerifyOTPForm(FlaskForm):
    otp = StringField('Verification Code', validators=[DataRequired(), Length(min=6, max=6)])
    submit = SubmitField('Verify Account')
# Single login form for both faculty and deans
class LoginForm(FlaskForm):
    email = StringField('Email / Admin Username', validators=[DataRequired()])
    password = PasswordField('Password', validators=[DataRequired()])
    remember_me = BooleanField('Remember Me')
    submit = SubmitField('Sign In')


# Form for FACULTY registration


class RegistrationForm(FlaskForm):
    full_name = StringField('Full Name', validators=[DataRequired()])
    email = StringField('Email', validators=[DataRequired(), Email()])
    
    # NEW: Contact Number
    contact_number = StringField('Contact Number', validators=[DataRequired(), Length(min=11, max=13)])
    
    password = PasswordField('Password', validators=[DataRequired(), NewPassword()])
    password2 = PasswordField('Repeat Password', validators=[DataRequired(), EqualTo('password')])
    
    
    # REMOVED: major = TextAreaField(...)
    
    # UPDATED CHOICES
    expertise_type = SelectField('Expertise Type', choices=[('', '-- Select Type --')] + EXPERTISE_CHOICES, validators=[DataRequired()])
    
    major_program = QuerySelectField('Major Program', 
                                     query_factory=program_query, 
                                     get_label='program_name', 
                                     allow_blank=True, 
                                     blank_text='-- Select Program --',
                                     validators=[Optional()])

    submit = SubmitField('Register Account')

class AdminAddUserForm(FlaskForm):
    full_name = StringField('Full Name', validators=[DataRequired()])
    email = StringField('Email', validators=[DataRequired(), Email()])
    
    # REMOVED: contact_number field
    
    password = PasswordField('Password', validators=[DataRequired(), NewPassword()])
    username = StringField('Admin Username (if role is Dean)', validators=[Optional()])
    role = SelectField('Role', choices=[('faculty', 'Teacher'), ('program_chair', 'Program Chair'), ('dean', 'Dean')], validators=[DataRequired()])
    department = SelectField('Department (if role is Dean)', choices=[('', '-- Select Department --'), ('CCBA', 'CCBA'), ('COC', 'COC')],
                             validators=[Optional()])
    
    expertise_type = SelectField('Expertise Type (for Faculty)', choices=[('', '-- Select Type --')] + EXPERTISE_CHOICES, validators=[Optional()])

    program = QuerySelectField('Program (Professional Subject Teacher or Program Chair)', 
                               query_factory=lambda: Program.query.order_by(Program.program_code).all(), 
                               get_label='program_code', 
                               allow_blank=True, 
                               blank_text='-- Select Program --', 
                               validators=[Optional()])

    submit = SubmitField('Create User')

# Form to request a password reset email
class PasswordResetRequestForm(FlaskForm):
    email = StringField('Email', validators=[DataRequired(), Email()])
    submit = SubmitField('Request Password Reset')

# Form to actually reset the password
class PasswordResetForm(FlaskForm):
    password = PasswordField('New Password', validators=[DataRequired(), NewPassword()])
    password2 = PasswordField('Repeat New Password', validators=[DataRequired(), EqualTo('password')])
    submit = SubmitField('Reset Password')
class UserFilterForm(FlaskForm):
    role = SelectField('Filter by Role', choices=[
        ('', 'All Roles'),
        ('faculty', 'Teacher'),
        ('program_chair', 'Program Chair'),
        ('dean', 'Dean')
    ], default='')

    department = SelectField('Filter by Department')
    
    submit = SubmitField('Apply Filter')