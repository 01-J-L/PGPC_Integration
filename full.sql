-- =====================================================================
--  PGPC Integration  --  FULL DATABASE SCRIPT  (MySQL 8 / MariaDB 10.4+)
--  Padre Garcia Polytechnic College: Admission + Faculty + Grading +
--  Accounting, all in ONE database.
--
--  Generated from website/models.py (112 tables, migrations up to 0040). Safe to re-run:
--  every table uses CREATE TABLE IF NOT EXISTS and the seed data uses
--  ON DUPLICATE KEY UPDATE / WHERE NOT EXISTS.
--
--  HOW TO RUN
--    mysql -u <user> -p < pgpc_full_database.sql
--  The database name below must match DB_NAME in your .env file.
--
--  NOTES
--   * The Flask app ALSO creates missing tables at startup (db.create_all()),
--     so this script is optional for a fresh deploy - use it to build the DB
--     ahead of time, on a server where the app user cannot CREATE, or to
--     document the schema.
--   * Python-side defaults from the models (role='faculty', status='pending',
--     can_edit=1, ...) are written here as real MySQL DEFAULTs, so raw SQL
--     inserts that omit those columns also work.
--   * No user accounts are inserted. The 'admin' account is created
--     automatically at first login using ADMIN_INITIAL_PASSWORD from .env.
-- =====================================================================

CREATE DATABASE IF NOT EXISTS `pgpc_db`
  DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE `pgpc_db`;

SET NAMES utf8mb4;
SET FOREIGN_KEY_CHECKS = 0;

-- ---------------------------------------------------------------------
--  TABLE LIST (creation order = foreign-key dependency order)
--    1. academic_terms
--    2. admission_steps
--    3. batch_assessments_log
--    4. chart_of_accounts
--    5. faculty
--    6. faqs
--    7. grading_settings
--    8. hero_slides
--    9. journal_entries
--   10. news_articles
--   11. organization_discounts
--   12. page_content
--   13. programs
--   14. receipt_layout_settings
--   15. room
--   16. social_media_links
--   17. status_requirements
--   18. status_uploads
--   19. student_downloads
--   20. student_users
--   21. system_settings
--   22. system_users
--   23. time_slots
--   24. courses
--   25. journal_lines
--   26. program_careers
--   27. program_courses
--   28. program_objectives
--   29. sections
--   30. student_assessments
--   31. student_enrollment_records
--   32. subjects
--   33. users
--   34. announcements
--   35. applicants
--   36. faculty_assignments
--   37. prerequisites
--   38. student_grades
--   39. student_payments
--   40. subject_prerequisites
--   41. teaching_loads
--   42. application_messages
--   43. assessments
--   44. grades
--   45. student_discounts_applied
--   46. substitution_requests
--   47. voucher_returns
--   48. notifications
--   49. payments
-- ---------------------------------------------------------------------

-- ---- academic_terms ----------------------------------------------
CREATE TABLE IF NOT EXISTS academic_terms (
	id INTEGER NOT NULL AUTO_INCREMENT,
	year_name VARCHAR(50) NOT NULL,
	semester VARCHAR(50) NOT NULL,
	is_active BOOL NOT NULL DEFAULT 0,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
	max_units INTEGER DEFAULT 26,
	PRIMARY KEY (id),
	CONSTRAINT unique_term UNIQUE (year_name, semester)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- admission_steps ---------------------------------------------
CREATE TABLE IF NOT EXISTS admission_steps (
	id INTEGER NOT NULL AUTO_INCREMENT,
	step_number INTEGER NOT NULL,
	title VARCHAR(255) NOT NULL,
	description TEXT,
	icon_class VARCHAR(50) DEFAULT 'ri-number-1',
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
	PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- batch_assessments_log ---------------------------------------
CREATE TABLE IF NOT EXISTS batch_assessments_log (
	id INTEGER NOT NULL AUTO_INCREMENT,
	description VARCHAR(255),
	amount NUMERIC(10, 2),
	target_year VARCHAR(50),
	semester VARCHAR(50),
	course VARCHAR(100),
	year_level VARCHAR(50),
	scope VARCHAR(50),
	student_count INTEGER,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
	is_active TINYINT(1) NOT NULL DEFAULT 1,
	updated_by VARCHAR(150),
	deactivated_by VARCHAR(150),
	deactivated_at DATETIME,
	PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- chart_of_accounts -------------------------------------------
CREATE TABLE IF NOT EXISTS chart_of_accounts (
	id INTEGER NOT NULL AUTO_INCREMENT,
	account_code VARCHAR(20) NOT NULL,
	account_name VARCHAR(200) NOT NULL,
	type VARCHAR(30) NOT NULL,
	is_active BOOL DEFAULT 1,
	PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- faculty -----------------------------------------------------
CREATE TABLE IF NOT EXISTS faculty (
	id INTEGER NOT NULL AUTO_INCREMENT,
	name VARCHAR(255) NOT NULL,
	`role` VARCHAR(255) NOT NULL,
	image_filename VARCHAR(255),
	category VARCHAR(20) NOT NULL,
	PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- faqs --------------------------------------------------------
CREATE TABLE IF NOT EXISTS faqs (
	id INTEGER NOT NULL AUTO_INCREMENT,
	question TEXT NOT NULL,
	answer TEXT NOT NULL,
	sort_order INTEGER DEFAULT 0,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
	PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- grading_settings --------------------------------------------
CREATE TABLE IF NOT EXISTS grading_settings (
	id INTEGER NOT NULL AUTO_INCREMENT,
	active_school_year VARCHAR(20) NOT NULL DEFAULT '2024-2025',
	active_semester VARCHAR(20) NOT NULL DEFAULT '1st Semester',
	PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- hero_slides -------------------------------------------------
CREATE TABLE IF NOT EXISTS hero_slides (
	id INTEGER NOT NULL AUTO_INCREMENT,
	image_filename VARCHAR(255),
	intro_text VARCHAR(255),
	title_text VARCHAR(255),
	highlight_text VARCHAR(255),
	button_text VARCHAR(50) DEFAULT 'Learn More',
	button_link VARCHAR(255) DEFAULT '#',
	sort_order INTEGER DEFAULT 0,
	is_active BOOL DEFAULT 1,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
	PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- journal_entries ---------------------------------------------
CREATE TABLE IF NOT EXISTS journal_entries (
	id INTEGER NOT NULL AUTO_INCREMENT,
	entry_date DATE NOT NULL,
	description TEXT,
	reference_number VARCHAR(50),
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
	created_by INTEGER,
	PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- news_articles -----------------------------------------------
CREATE TABLE IF NOT EXISTS news_articles (
	id INTEGER NOT NULL AUTO_INCREMENT,
	title VARCHAR(255) NOT NULL,
	publish_date DATE,
	image_filename VARCHAR(255),
	description TEXT,
	read_more_link VARCHAR(255),
	PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- organization_discounts --------------------------------------
CREATE TABLE IF NOT EXISTS organization_discounts (
	id INTEGER NOT NULL AUTO_INCREMENT,
	name VARCHAR(100) NOT NULL,
	discount_amount NUMERIC(10, 2) NOT NULL DEFAULT 0.0,
	PRIMARY KEY (id),
	UNIQUE (name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- page_content ------------------------------------------------
CREATE TABLE IF NOT EXISTS page_content (
	content_key VARCHAR(50) NOT NULL,
	content_value TEXT,
	PRIMARY KEY (content_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- programs ----------------------------------------------------
CREATE TABLE IF NOT EXISTS programs (
	program_id VARCHAR(50) NOT NULL,
	title VARCHAR(255) NOT NULL,
	hero_image_filename VARCHAR(255),
	description TEXT,
	admission_link_endpoint VARCHAR(255) DEFAULT 'views.existing_or_not',
	total_units INTEGER DEFAULT 0,
	max_units INTEGER DEFAULT 26,
	program_code VARCHAR(20),
	program_name VARCHAR(200),
	PRIMARY KEY (program_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- receipt_layout_settings -------------------------------------
CREATE TABLE IF NOT EXISTS receipt_layout_settings (
	field_id VARCHAR(50) NOT NULL,
	top_pos VARCHAR(20) DEFAULT '0%%',
	left_pos VARCHAR(20) DEFAULT '0%%',
	font_size VARCHAR(10) DEFAULT '14px',
	is_visible BOOL DEFAULT 1,
	PRIMARY KEY (field_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- room --------------------------------------------------------
CREATE TABLE IF NOT EXISTS room (
	id INTEGER NOT NULL AUTO_INCREMENT,
	room_name VARCHAR(50) NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (room_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- social_media_links ------------------------------------------
CREATE TABLE IF NOT EXISTS social_media_links (
	id INTEGER NOT NULL AUTO_INCREMENT,
	platform_name VARCHAR(50) NOT NULL,
	url VARCHAR(255) NOT NULL,
	icon_class VARCHAR(50) NOT NULL,
	PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- status_requirements -----------------------------------------
CREATE TABLE IF NOT EXISTS status_requirements (
	id INTEGER NOT NULL AUTO_INCREMENT,
	status_key VARCHAR(50) NOT NULL,
	requirement_text VARCHAR(255) NOT NULL,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
	PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- status_uploads ----------------------------------------------
CREATE TABLE IF NOT EXISTS status_uploads (
	id INTEGER NOT NULL AUTO_INCREMENT,
	status_key VARCHAR(50) NOT NULL,
	program_id VARCHAR(50),
	file_filename VARCHAR(255) NOT NULL,
	display_name VARCHAR(255) NOT NULL,
	file_type VARCHAR(50),
	uploaded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
	PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- student_downloads -------------------------------------------
CREATE TABLE IF NOT EXISTS student_downloads (
	id INTEGER NOT NULL AUTO_INCREMENT,
	category VARCHAR(50) NOT NULL,
	title VARCHAR(100) NOT NULL,
	filename VARCHAR(255) NOT NULL,
	uploaded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
	target_program VARCHAR(100) DEFAULT 'All',
	target_year_level VARCHAR(50) DEFAULT 'All',
	target_section VARCHAR(100) DEFAULT 'All',
	PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- student_users -----------------------------------------------
CREATE TABLE IF NOT EXISTS student_users (
	id INTEGER NOT NULL AUTO_INCREMENT,
	email VARCHAR(255) NOT NULL,
	password VARCHAR(255) NOT NULL,
	otp_code VARCHAR(10),
	otp_expiry DATETIME,
	is_verified BOOL NOT NULL DEFAULT 0,
	student_type VARCHAR(10) NOT NULL DEFAULT 'new',
	old_student_id VARCHAR(255),
	reset_token VARCHAR(128),
	reset_token_expiry DATETIME,
	created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
	updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
	PRIMARY KEY (id),
	UNIQUE (email)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- system_settings ---------------------------------------------
CREATE TABLE IF NOT EXISTS system_settings (
	setting_key VARCHAR(50) NOT NULL,
	setting_value VARCHAR(255) NOT NULL,
	PRIMARY KEY (setting_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- system_users ------------------------------------------------
CREATE TABLE IF NOT EXISTS system_users (
	id INTEGER NOT NULL AUTO_INCREMENT,
	username VARCHAR(50) NOT NULL,
	password VARCHAR(255) NOT NULL,
	`role` VARCHAR(20) NOT NULL,
	full_name VARCHAR(100),
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
	can_edit BOOL DEFAULT 1,
	department VARCHAR(100),
	email VARCHAR(100),
	`system` VARCHAR(20) DEFAULT 'admission',
	PRIMARY KEY (id),
	UNIQUE (username)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- time_slots --------------------------------------------------
CREATE TABLE IF NOT EXISTS time_slots (
	id INTEGER NOT NULL AUTO_INCREMENT,
	start_time TIME NOT NULL,
	end_time TIME NOT NULL,
	is_default BOOL NOT NULL DEFAULT 0,
	PRIMARY KEY (id),
	UNIQUE (start_time),
	UNIQUE (end_time)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- courses -----------------------------------------------------
CREATE TABLE IF NOT EXISTS courses (
	id INTEGER NOT NULL AUTO_INCREMENT,
	program_id VARCHAR(50) NOT NULL,
	course_code VARCHAR(20) NOT NULL,
	course_description VARCHAR(200) NOT NULL,
	units INTEGER NOT NULL,
	year INTEGER NOT NULL,
	semester INTEGER NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(program_id) REFERENCES programs (program_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- journal_lines -----------------------------------------------
CREATE TABLE IF NOT EXISTS journal_lines (
	id INTEGER NOT NULL AUTO_INCREMENT,
	journal_entry_id INTEGER NOT NULL,
	account_id INTEGER NOT NULL,
	debit NUMERIC(15, 2) DEFAULT 0.0,
	credit NUMERIC(15, 2) DEFAULT 0.0,
	PRIMARY KEY (id),
	FOREIGN KEY(journal_entry_id) REFERENCES journal_entries (id),
	FOREIGN KEY(account_id) REFERENCES chart_of_accounts (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- program_careers ---------------------------------------------
CREATE TABLE IF NOT EXISTS program_careers (
	id INTEGER NOT NULL AUTO_INCREMENT,
	program_id VARCHAR(50) NOT NULL,
	career_text VARCHAR(255) NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(program_id) REFERENCES programs (program_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- program_courses ---------------------------------------------
CREATE TABLE IF NOT EXISTS program_courses (
	id INTEGER NOT NULL AUTO_INCREMENT,
	program_id VARCHAR(50) NOT NULL,
	course_code VARCHAR(50),
	course_name VARCHAR(255) NOT NULL,
	course_description TEXT,
	PRIMARY KEY (id),
	FOREIGN KEY(program_id) REFERENCES programs (program_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- program_objectives ------------------------------------------
CREATE TABLE IF NOT EXISTS program_objectives (
	id INTEGER NOT NULL AUTO_INCREMENT,
	program_id VARCHAR(50) NOT NULL,
	objective_text TEXT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(program_id) REFERENCES programs (program_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- sections ----------------------------------------------------
CREATE TABLE IF NOT EXISTS `sections` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `program_id` varchar(50) NOT NULL,
  `year_level` varchar(20) NOT NULL,
  `section_name` varchar(50) NOT NULL,
  `section_letter` varchar(5) NOT NULL,
  `max_students` int(11) DEFAULT 60,
  `current_students` int(11) DEFAULT 0,
  `is_active` tinyint(1) DEFAULT 1,
  `created_at` datetime DEFAULT current_timestamp(),
  `updated_at` datetime DEFAULT current_timestamp() ON UPDATE current_timestamp(),
  `semester` int(11) DEFAULT NULL,
  `school_year` varchar(9) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `program_id` (`program_id`,`year_level`,`section_name`),
  KEY `ix_sections_school_year` (`school_year`),
  KEY `ix_sections_program_year` (`program_id`,`year_level`,`school_year`,`semester`),
  CONSTRAINT `sections_ibfk_1` FOREIGN KEY (`program_id`) REFERENCES `programs` (`program_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- student_assessments -----------------------------------------
CREATE TABLE IF NOT EXISTS student_assessments (
	id INTEGER NOT NULL AUTO_INCREMENT,
	student_user_id INTEGER NOT NULL,
	description VARCHAR(200) NOT NULL,
	total_amount NUMERIC(12, 2) NOT NULL DEFAULT 0.0,
	amount_paid NUMERIC(12, 2) NOT NULL DEFAULT 0.0,
	balance NUMERIC(12, 2) NOT NULL DEFAULT 0.0,
	status VARCHAR(20) DEFAULT 'unpaid',
	academic_year VARCHAR(20),
	semester VARCHAR(20),
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
	PRIMARY KEY (id),
	FOREIGN KEY(student_user_id) REFERENCES student_users (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- student_enrollment_records ----------------------------------
CREATE TABLE IF NOT EXISTS student_enrollment_records (
	id INTEGER NOT NULL AUTO_INCREMENT,
	student_user_id INTEGER NOT NULL,
	academic_term_id INTEGER NOT NULL,
	year_level VARCHAR(50),
	enrollment_semester VARCHAR(50),
	enrollment_status VARCHAR(50) DEFAULT 'Enrolling',
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
	is_approved_by_president BOOL DEFAULT 0,
	president_approval_date DATETIME,
	is_approved_by_accounting BOOL DEFAULT 0,
	accounting_approval_date DATETIME,
	is_approved_by_dean BOOL DEFAULT 0,
	dean_approval_date DATETIME,
	PRIMARY KEY (id),
	CONSTRAINT unique_enrollment UNIQUE (student_user_id, academic_term_id),
	FOREIGN KEY(student_user_id) REFERENCES student_users (id),
	FOREIGN KEY(academic_term_id) REFERENCES academic_terms (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- subjects ----------------------------------------------------
CREATE TABLE IF NOT EXISTS subjects (
	id INTEGER NOT NULL AUTO_INCREMENT,
	subject_code VARCHAR(20) NOT NULL,
	subject_title VARCHAR(255) NOT NULL,
	program_id VARCHAR(50) NOT NULL,
	units NUMERIC(3, 1) DEFAULT 3.0,
	semester INTEGER,
	prerequisite_subject_id INTEGER,
	year_level INTEGER,
	PRIMARY KEY (id),
	UNIQUE (subject_code),
	FOREIGN KEY(program_id) REFERENCES programs (program_id),
	FOREIGN KEY(prerequisite_subject_id) REFERENCES subjects (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- users -------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
	id INTEGER NOT NULL AUTO_INCREMENT,
	username VARCHAR(64),
	email VARCHAR(120) NOT NULL,
	password_hash VARCHAR(256),
	`role` VARCHAR(20) NOT NULL DEFAULT 'faculty',
	status VARCHAR(20) NOT NULL DEFAULT 'pending',
	full_name VARCHAR(150) NOT NULL,
	contact_number VARCHAR(20),
	department VARCHAR(100),
	`system` VARCHAR(20) NOT NULL DEFAULT 'faculty',
	can_edit BOOL NOT NULL DEFAULT 1,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
	password_hash_alt VARCHAR(256),
	baccalaureate_degree VARCHAR(150),
	baccalaureate_year_grad INTEGER,
	highest_edu_attainment VARCHAR(150),
	highest_edu_year_grad VARCHAR(20),
	industry_experience TEXT,
	is_licensed BOOL DEFAULT 0,
	major VARCHAR(100),
	subjects_taught TEXT,
	otp VARCHAR(6),
	otp_expiration DATETIME,
	hourly_rate FLOAT DEFAULT 0.0,
	expertise_type VARCHAR(10),
	program_id VARCHAR(50),
	PRIMARY KEY (id),
	FOREIGN KEY(program_id) REFERENCES programs (program_id),
	UNIQUE INDEX ix_users_email (email),
	UNIQUE INDEX ix_users_username (username)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- announcements -----------------------------------------------
CREATE TABLE IF NOT EXISTS `announcements` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `title` varchar(255) NOT NULL,
  `content` text NOT NULL,
  `read_more_link` varchar(500) DEFAULT NULL,
  `is_active` tinyint(1) NOT NULL DEFAULT 1,
  `created_at` datetime NOT NULL DEFAULT current_timestamp(),
  `updated_at` datetime NOT NULL DEFAULT current_timestamp() ON UPDATE current_timestamp(),
  `image_filename` varchar(255) DEFAULT NULL,
  `user_id` int(11) DEFAULT NULL,
  `timestamp` datetime DEFAULT NULL,
  `category` varchar(50) DEFAULT NULL,
  `is_important` tinyint(1) NOT NULL DEFAULT 0,
  PRIMARY KEY (`id`),
  KEY `user_id` (`user_id`),
  CONSTRAINT `announcements_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- applicants --------------------------------------------------
CREATE TABLE IF NOT EXISTS `applicants` (
  `applicant_id` int(11) NOT NULL AUTO_INCREMENT,
  `student_user_id` int(11) NOT NULL,
  `program_choice` varchar(255) DEFAULT NULL,
  `last_name` varchar(100) NOT NULL,
  `first_name` varchar(100) NOT NULL,
  `middle_name` varchar(100) DEFAULT NULL,
  `date_of_birth` date NOT NULL,
  `place_of_birth` text DEFAULT NULL,
  `sex` varchar(20) NOT NULL,
  `civil_status` varchar(50) NOT NULL,
  `religion` varchar(100) NOT NULL,
  `citizenship` varchar(100) NOT NULL,
  `mobile_number` varchar(30) NOT NULL,
  `email_address` varchar(255) NOT NULL,
  `permanent_address_street_barangay` text DEFAULT NULL,
  `permanent_address_city_municipality` varchar(100) NOT NULL,
  `permanent_address_province` varchar(100) NOT NULL,
  `permanent_address_postal_code` varchar(20) NOT NULL,
  `cultural_minority_group` text DEFAULT NULL,
  `physical_disability` text DEFAULT NULL,
  `control_number` varchar(50) DEFAULT NULL,
  `permit_control_no` varchar(50) DEFAULT NULL,
  `old_student_id` varchar(255) DEFAULT NULL,
  `permit_exam_date` date DEFAULT NULL,
  `permit_exam_time` varchar(100) DEFAULT NULL,
  `permit_testing_room` varchar(100) DEFAULT NULL,
  `date_of_application` date NOT NULL,
  `academic_year` varchar(20) NOT NULL,
  `average_family_income` varchar(100) NOT NULL,
  `father_name` varchar(255) DEFAULT NULL,
  `father_occupation` varchar(100) DEFAULT NULL,
  `father_company_address` text DEFAULT NULL,
  `father_contact_number` varchar(30) DEFAULT NULL,
  `mother_maiden_name` varchar(255) DEFAULT NULL,
  `mother_occupation` varchar(100) DEFAULT NULL,
  `mother_company_address` text DEFAULT NULL,
  `mother_contact_number` varchar(30) DEFAULT NULL,
  `guardian_name` varchar(255) NOT NULL,
  `guardian_occupation` varchar(100) NOT NULL,
  `guardian_company_address` text DEFAULT NULL,
  `guardian_contact_number` varchar(30) NOT NULL,
  `senior_high_school` text DEFAULT NULL,
  `senior_high_school_address` text DEFAULT NULL,
  `senior_high_school_track_strand` varchar(100) NOT NULL,
  `senior_high_school_year_from` varchar(10) NOT NULL,
  `senior_high_school_year_to` varchar(10) NOT NULL,
  `tertiary_school` text DEFAULT NULL,
  `tertiary_school_address` text DEFAULT NULL,
  `tertiary_course` text DEFAULT NULL,
  `tertiary_year_from` varchar(10) DEFAULT NULL,
  `tertiary_year_to` varchar(10) DEFAULT NULL,
  `photo` mediumblob DEFAULT NULL,
  `photo_mimetype` varchar(100) DEFAULT NULL,
  `shs_diploma_file` mediumblob DEFAULT NULL,
  `shs_diploma_filename` varchar(255) DEFAULT NULL,
  `shs_diploma_mimetype` varchar(100) DEFAULT NULL,
  `shs_card_file` mediumblob DEFAULT NULL,
  `shs_card_filename` varchar(255) DEFAULT NULL,
  `shs_card_mimetype` varchar(100) DEFAULT NULL,
  `birth_certificate_file` mediumblob DEFAULT NULL,
  `birth_certificate_filename` varchar(255) DEFAULT NULL,
  `birth_certificate_mimetype` varchar(100) DEFAULT NULL,
  `application_status` varchar(50) NOT NULL DEFAULT 'Pending',
  `original_enrollment_status` varchar(50) DEFAULT NULL,
  `original_academic_term` varchar(100) DEFAULT NULL,
  `exam_status` varchar(50) DEFAULT NULL,
  `admin_notes` text DEFAULT NULL,
  `agreements` varchar(10) NOT NULL,
  `final_submission_date` date NOT NULL,
  `submitted_at` datetime NOT NULL DEFAULT current_timestamp(),
  `decision_date` datetime DEFAULT NULL,
  `last_updated_at` datetime NOT NULL DEFAULT current_timestamp() ON UPDATE current_timestamp(),
  `enrollment_year_level` varchar(20) DEFAULT NULL,
  `enrollment_semester` varchar(20) DEFAULT NULL,
  `enrollment_student_type` varchar(20) DEFAULT NULL,
  `inventory_gender` varchar(255) DEFAULT NULL,
  `inventory_age` varchar(50) DEFAULT NULL,
  `inventory_religion` varchar(255) DEFAULT NULL,
  `inventory_complete_address` text DEFAULT NULL,
  `inventory_mobile_number` varchar(255) DEFAULT NULL,
  `inventory_facebook_account` text DEFAULT NULL,
  `inventory_interest_hobbies` text DEFAULT NULL,
  `inventory_health_condition` text DEFAULT NULL,
  `inventory_pre_elementary_school` text DEFAULT NULL,
  `inventory_pre_elementary_dates` varchar(255) DEFAULT NULL,
  `inventory_pre_elementary_awards` text DEFAULT NULL,
  `inventory_elementary_school` text DEFAULT NULL,
  `inventory_elementary_dates` varchar(255) DEFAULT NULL,
  `inventory_elementary_awards` text DEFAULT NULL,
  `inventory_secondary_school` text DEFAULT NULL,
  `inventory_secondary_dates` varchar(255) DEFAULT NULL,
  `inventory_secondary_awards` text DEFAULT NULL,
  `inventory_vocational_school` text DEFAULT NULL,
  `inventory_vocational_dates` varchar(255) DEFAULT NULL,
  `inventory_vocational_awards` text DEFAULT NULL,
  `inventory_father_name` varchar(255) DEFAULT NULL,
  `inventory_father_age` varchar(50) DEFAULT NULL,
  `inventory_father_status` varchar(255) DEFAULT NULL,
  `inventory_father_education` text DEFAULT NULL,
  `inventory_father_occupation` text DEFAULT NULL,
  `inventory_father_contact` varchar(255) DEFAULT NULL,
  `inventory_mother_name` varchar(255) DEFAULT NULL,
  `inventory_mother_age` varchar(50) DEFAULT NULL,
  `inventory_mother_status` varchar(255) DEFAULT NULL,
  `inventory_mother_education` text DEFAULT NULL,
  `inventory_mother_occupation` text DEFAULT NULL,
  `inventory_mother_contact` varchar(255) DEFAULT NULL,
  `inventory_parents_marital_status` varchar(255) DEFAULT NULL,
  `inventory_number_of_children` varchar(50) DEFAULT NULL,
  `inventory_number_of_brothers` varchar(50) DEFAULT NULL,
  `inventory_number_of_sisters` varchar(50) DEFAULT NULL,
  `inventory_guardian_name` varchar(255) DEFAULT NULL,
  `inventory_guardian_relationship` text DEFAULT NULL,
  `inventory_guardian_contact` varchar(255) DEFAULT NULL,
  `inventory_family_income` varchar(255) DEFAULT NULL,
  `inventory_favorite_colors` text DEFAULT NULL,
  `inventory_favorite_sports` text DEFAULT NULL,
  `inventory_favorite_foods` text DEFAULT NULL,
  `inventory_family_description` text DEFAULT NULL,
  `inventory_emergency_contact_name` varchar(255) DEFAULT NULL,
  `inventory_emergency_contact_number` varchar(255) DEFAULT NULL,
  `inventory_emergency_contact_relationship` varchar(255) DEFAULT NULL,
  `enrollment_good_moral_file` mediumblob DEFAULT NULL,
  `enrollment_good_moral_filename` varchar(255) DEFAULT NULL,
  `enrollment_good_moral_mimetype` varchar(100) DEFAULT NULL,
  `enrollment_psa_birth_file` mediumblob DEFAULT NULL,
  `enrollment_psa_birth_filename` varchar(255) DEFAULT NULL,
  `enrollment_psa_birth_mimetype` varchar(100) DEFAULT NULL,
  `enrollment_photos_2x2_file` mediumblob DEFAULT NULL,
  `enrollment_photos_2x2_filename` varchar(255) DEFAULT NULL,
  `enrollment_photos_2x2_mimetype` varchar(100) DEFAULT NULL,
  `enrollment_entrance_fee_proof_file` mediumblob DEFAULT NULL,
  `enrollment_entrance_fee_proof_filename` varchar(255) DEFAULT NULL,
  `enrollment_entrance_fee_proof_mimetype` varchar(100) DEFAULT NULL,
  `enrollment_voters_id_file` mediumblob DEFAULT NULL,
  `enrollment_voters_id_filename` varchar(255) DEFAULT NULL,
  `enrollment_voters_id_mimetype` varchar(100) DEFAULT NULL,
  `enrollment_cbs_file` mediumblob DEFAULT NULL,
  `enrollment_cbs_filename` varchar(255) DEFAULT NULL,
  `enrollment_cbs_mimetype` varchar(100) DEFAULT NULL,
  `enrollment_brgy_cert_file` mediumblob DEFAULT NULL,
  `enrollment_brgy_cert_filename` varchar(255) DEFAULT NULL,
  `enrollment_brgy_cert_mimetype` varchar(100) DEFAULT NULL,
  `enrollment_shs_card_file` mediumblob DEFAULT NULL,
  `enrollment_shs_card_filename` varchar(255) DEFAULT NULL,
  `enrollment_shs_card_mimetype` varchar(100) DEFAULT NULL,
  `enrollment_shs_diploma_file` mediumblob DEFAULT NULL,
  `enrollment_shs_diploma_filename` varchar(255) DEFAULT NULL,
  `enrollment_shs_diploma_mimetype` varchar(100) DEFAULT NULL,
  `is_approved_by_president` tinyint(1) NOT NULL DEFAULT 0,
  `president_approval_date` datetime DEFAULT NULL,
  `is_approved_by_accounting` tinyint(1) NOT NULL DEFAULT 0,
  `accounting_approval_date` datetime DEFAULT NULL,
  `is_approved_by_dean` tinyint(1) NOT NULL DEFAULT 0,
  `dean_approval_date` datetime DEFAULT NULL,
  `section_id` int(11) DEFAULT NULL,
  `pwd_id_file` mediumblob DEFAULT NULL,
  `pwd_id_filename` varchar(255) DEFAULT NULL,
  `pwd_id_mimetype` varchar(100) DEFAULT NULL,
  `is_section_permanent` tinyint(1) DEFAULT 0,
  `organization` varchar(100) DEFAULT NULL,
  PRIMARY KEY (`applicant_id`),
  UNIQUE KEY `control_number` (`control_number`),
  UNIQUE KEY `permit_control_no` (`permit_control_no`),
  KEY `student_user_id` (`student_user_id`),
  KEY `section_id` (`section_id`),
  KEY `ix_applicants_status` (`application_status`),
  KEY `ix_applicants_name` (`last_name`,`first_name`),
  CONSTRAINT `applicants_ibfk_1` FOREIGN KEY (`student_user_id`) REFERENCES `student_users` (`id`),
  CONSTRAINT `applicants_ibfk_2` FOREIGN KEY (`section_id`) REFERENCES `sections` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- faculty_assignments -----------------------------------------
CREATE TABLE IF NOT EXISTS faculty_assignments (
	id INTEGER NOT NULL AUTO_INCREMENT,
	faculty_id INTEGER NOT NULL,
	subject_id INTEGER NOT NULL,
	section_id INTEGER NOT NULL,
	p_max_q1 INTEGER DEFAULT 10,
	p_max_q2 INTEGER DEFAULT 10,
	p_max_q3 INTEGER DEFAULT 0,
	p_max_q4 INTEGER DEFAULT 0,
	p_max_q5 INTEGER DEFAULT 0,
	p_max_r INTEGER DEFAULT 100,
	p_max_act1 INTEGER DEFAULT 50,
	p_max_act2 INTEGER DEFAULT 50,
	p_max_act3 INTEGER DEFAULT 50,
	p_max_act4 INTEGER DEFAULT 0,
	p_max_act5 INTEGER DEFAULT 0,
	p_max_exam INTEGER DEFAULT 100,
	m_max_q1 INTEGER DEFAULT 10,
	m_max_q2 INTEGER DEFAULT 0,
	m_max_q3 INTEGER DEFAULT 0,
	m_max_q4 INTEGER DEFAULT 0,
	m_max_q5 INTEGER DEFAULT 0,
	m_max_r INTEGER DEFAULT 100,
	m_max_act1 INTEGER DEFAULT 50,
	m_max_act2 INTEGER DEFAULT 0,
	m_max_act3 INTEGER DEFAULT 0,
	m_max_act4 INTEGER DEFAULT 0,
	m_max_act5 INTEGER DEFAULT 0,
	m_max_exam INTEGER DEFAULT 100,
	f_max_q1 INTEGER DEFAULT 10,
	f_max_q2 INTEGER DEFAULT 0,
	f_max_q3 INTEGER DEFAULT 0,
	f_max_q4 INTEGER DEFAULT 0,
	f_max_q5 INTEGER DEFAULT 0,
	f_max_r INTEGER DEFAULT 100,
	f_max_act1 INTEGER DEFAULT 50,
	f_max_act2 INTEGER DEFAULT 50,
	f_max_act3 INTEGER DEFAULT 50,
	f_max_act4 INTEGER DEFAULT 0,
	f_max_act5 INTEGER DEFAULT 0,
	f_max_exam INTEGER DEFAULT 100,
	PRIMARY KEY (id),
	FOREIGN KEY(faculty_id) REFERENCES users (id),
	FOREIGN KEY(subject_id) REFERENCES subjects (id),
	FOREIGN KEY(section_id) REFERENCES sections (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- prerequisites -----------------------------------------------
CREATE TABLE IF NOT EXISTS prerequisites (
	id INTEGER NOT NULL AUTO_INCREMENT,
	subject_id INTEGER NOT NULL,
	prerequisite_subject_id INTEGER NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (subject_id, prerequisite_subject_id),
	FOREIGN KEY(subject_id) REFERENCES subjects (id),
	FOREIGN KEY(prerequisite_subject_id) REFERENCES subjects (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- student_grades ----------------------------------------------
CREATE TABLE IF NOT EXISTS student_grades (
	id INTEGER NOT NULL AUTO_INCREMENT,
	student_user_id INTEGER NOT NULL,
	subject_id INTEGER NOT NULL,
	grade NUMERIC(4, 2),
	remarks VARCHAR(20) NOT NULL,
	academic_year VARCHAR(20) NOT NULL,
	semester VARCHAR(50) NOT NULL,
	created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
	updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
	percentage INTEGER,
	PRIMARY KEY (id),
	CONSTRAINT uq_student_grades UNIQUE (student_user_id, subject_id, academic_year, semester),
	FOREIGN KEY(student_user_id) REFERENCES student_users (id),
	FOREIGN KEY(subject_id) REFERENCES subjects (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- student_payments --------------------------------------------
CREATE TABLE IF NOT EXISTS student_payments (
	id INTEGER NOT NULL AUTO_INCREMENT,
	student_user_id INTEGER NOT NULL,
	assessment_id INTEGER,
	receipt_number VARCHAR(60) NOT NULL,
	amount_paid NUMERIC(12, 2) NOT NULL,
	payment_date DATE NOT NULL,
	payment_method VARCHAR(50),
	remark VARCHAR(100),
	cashier_username VARCHAR(80),
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
	PRIMARY KEY (id),
	FOREIGN KEY(student_user_id) REFERENCES student_users (id),
	FOREIGN KEY(assessment_id) REFERENCES student_assessments (id),
	UNIQUE (receipt_number)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- subject_prerequisites ---------------------------------------
CREATE TABLE IF NOT EXISTS subject_prerequisites (
	subject_id INTEGER NOT NULL,
	prerequisite_id INTEGER NOT NULL,
	PRIMARY KEY (subject_id, prerequisite_id),
	FOREIGN KEY(subject_id) REFERENCES subjects (id),
	FOREIGN KEY(prerequisite_id) REFERENCES subjects (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- teaching_loads ----------------------------------------------
CREATE TABLE IF NOT EXISTS teaching_loads (
	id INTEGER NOT NULL AUTO_INCREMENT,
	user_id INTEGER NOT NULL,
	course_code VARCHAR(20) NOT NULL,
	course_description VARCHAR(200),
	section VARCHAR(20) NOT NULL,
	day VARCHAR(20) NOT NULL,
	time_start TIME NOT NULL,
	time_end TIME NOT NULL,
	room VARCHAR(20),
	school_year VARCHAR(9),
	is_published BOOL NOT NULL DEFAULT 1,
	PRIMARY KEY (id),
	FOREIGN KEY(user_id) REFERENCES users (id),
	INDEX ix_teaching_loads_school_year (school_year)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- application_messages ----------------------------------------
CREATE TABLE IF NOT EXISTS `application_messages` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `applicant_id` int(11) NOT NULL,
  `sender_type` varchar(20) NOT NULL,
  `sender_name` varchar(255) DEFAULT NULL,
  `admin_role` varchar(20) DEFAULT NULL,
  `message_text` text NOT NULL,
  `is_read` tinyint(1) DEFAULT 0,
  `created_at` datetime DEFAULT current_timestamp(),
  `sender_user_id` int(11) DEFAULT NULL,
  `edited_at` datetime DEFAULT NULL,
  `deleted_at` datetime DEFAULT NULL,
  `deleted_by` varchar(150) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_messages_thread` (`applicant_id`,`admin_role`,`created_at`),
  KEY `ix_messages_unread` (`admin_role`,`sender_type`,`is_read`),
  CONSTRAINT `application_messages_ibfk_1` FOREIGN KEY (`applicant_id`) REFERENCES `applicants` (`applicant_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- assessments -------------------------------------------------
CREATE TABLE IF NOT EXISTS assessments (
	id INTEGER NOT NULL AUTO_INCREMENT,
	student_id INTEGER NOT NULL,
	description VARCHAR(255) NOT NULL,
	total_amount NUMERIC(10, 2) NOT NULL,
	amount_paid NUMERIC(10, 2) DEFAULT 0.0,
	balance NUMERIC(10, 2) NOT NULL,
	status VARCHAR(20) DEFAULT 'unpaid',
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
	batch_id INTEGER,
	PRIMARY KEY (id),
	FOREIGN KEY(student_id) REFERENCES applicants (applicant_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- grades ------------------------------------------------------
CREATE TABLE IF NOT EXISTS grades (
	id INTEGER NOT NULL AUTO_INCREMENT,
	student_id INTEGER NOT NULL,
	subject_id INTEGER NOT NULL,
	faculty_id INTEGER NOT NULL,
	p_q1 FLOAT DEFAULT 0,
	p_q2 FLOAT DEFAULT 0,
	p_q3 FLOAT DEFAULT 0,
	p_q4 FLOAT DEFAULT 0,
	p_q5 FLOAT DEFAULT 0,
	p_act1 FLOAT DEFAULT 0,
	p_act2 FLOAT DEFAULT 0,
	p_act3 FLOAT DEFAULT 0,
	p_act4 FLOAT DEFAULT 0,
	p_act5 FLOAT DEFAULT 0,
	p_recit FLOAT DEFAULT 0,
	p_exam FLOAT DEFAULT 0,
	m_q1 FLOAT DEFAULT 0,
	m_q2 FLOAT DEFAULT 0,
	m_q3 FLOAT DEFAULT 0,
	m_q4 FLOAT DEFAULT 0,
	m_q5 FLOAT DEFAULT 0,
	m_act1 FLOAT DEFAULT 0,
	m_act2 FLOAT DEFAULT 0,
	m_act3 FLOAT DEFAULT 0,
	m_act4 FLOAT DEFAULT 0,
	m_act5 FLOAT DEFAULT 0,
	m_recit FLOAT DEFAULT 0,
	m_exam FLOAT DEFAULT 0,
	f_q1 FLOAT DEFAULT 0,
	f_q2 FLOAT DEFAULT 0,
	f_q3 FLOAT DEFAULT 0,
	f_q4 FLOAT DEFAULT 0,
	f_q5 FLOAT DEFAULT 0,
	f_act1 FLOAT DEFAULT 0,
	f_act2 FLOAT DEFAULT 0,
	f_act3 FLOAT DEFAULT 0,
	f_act4 FLOAT DEFAULT 0,
	f_act5 FLOAT DEFAULT 0,
	f_recit FLOAT DEFAULT 0,
	f_exam FLOAT DEFAULT 0,
	prelim_grade FLOAT,
	midterm_grade FLOAT,
	midterm_standing FLOAT,
	final_term_grade FLOAT,
	final_grade FLOAT,
	final_grade_point FLOAT,
	PRIMARY KEY (id),
	FOREIGN KEY(student_id) REFERENCES applicants (applicant_id),
	FOREIGN KEY(subject_id) REFERENCES subjects (id),
	FOREIGN KEY(faculty_id) REFERENCES users (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- student_discounts_applied -----------------------------------
CREATE TABLE IF NOT EXISTS student_discounts_applied (
	id INTEGER NOT NULL AUTO_INCREMENT,
	student_id INTEGER NOT NULL,
	org_discount_id INTEGER NOT NULL,
	date_applied DATETIME DEFAULT CURRENT_TIMESTAMP,
	applied_by VARCHAR(100),
	PRIMARY KEY (id),
	FOREIGN KEY(student_id) REFERENCES applicants (applicant_id),
	FOREIGN KEY(org_discount_id) REFERENCES organization_discounts (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- substitution_requests ---------------------------------------
CREATE TABLE IF NOT EXISTS substitution_requests (
	id INTEGER NOT NULL AUTO_INCREMENT,
	teaching_load_id INTEGER NOT NULL,
	original_teacher_id INTEGER NOT NULL,
	substitute_teacher_id INTEGER,
	date_of_absence DATE NOT NULL,
	status VARCHAR(50) NOT NULL DEFAULT 'pending',
	reason TEXT,
	proof_file VARCHAR(255),
	timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
	PRIMARY KEY (id),
	FOREIGN KEY(teaching_load_id) REFERENCES teaching_loads (id),
	FOREIGN KEY(original_teacher_id) REFERENCES users (id),
	FOREIGN KEY(substitute_teacher_id) REFERENCES users (id),
	INDEX ix_substitution_requests_timestamp (timestamp)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- voucher_returns ---------------------------------------------
CREATE TABLE IF NOT EXISTS voucher_returns (
	id INTEGER NOT NULL AUTO_INCREMENT,
	student_id INTEGER NOT NULL,
	school_year VARCHAR(50),
	semester VARCHAR(50),
	returned_at DATETIME DEFAULT CURRENT_TIMESTAMP,
	returned_by VARCHAR(100),
	amount NUMERIC(10, 2) DEFAULT 0.0,
	PRIMARY KEY (id),
	FOREIGN KEY(student_id) REFERENCES applicants (applicant_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- notifications -----------------------------------------------
CREATE TABLE IF NOT EXISTS notifications (
	id INTEGER NOT NULL AUTO_INCREMENT,
	user_id INTEGER NOT NULL,
	substitution_request_id INTEGER,
	message TEXT NOT NULL,
	is_read BOOL NOT NULL DEFAULT 0,
	timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
	PRIMARY KEY (id),
	FOREIGN KEY(user_id) REFERENCES users (id),
	FOREIGN KEY(substitution_request_id) REFERENCES substitution_requests (id),
	INDEX ix_notifications_timestamp (timestamp)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- payments ----------------------------------------------------
CREATE TABLE IF NOT EXISTS `payments` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `student_id` int(11) NOT NULL,
  `assessment_id` int(11) DEFAULT NULL,
  `amount_paid` decimal(10,2) NOT NULL,
  `payment_date` date NOT NULL,
  `payment_method` varchar(50) DEFAULT 'Cash',
  `remark` varchar(100) DEFAULT NULL,
  `receipt_number` varchar(50) DEFAULT NULL,
  `cashier_username` varchar(100) DEFAULT NULL,
  `created_at` datetime DEFAULT current_timestamp(),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_payments_receipt_number` (`receipt_number`),
  KEY `student_id` (`student_id`),
  KEY `assessment_id` (`assessment_id`),
  KEY `ix_payments_payment_date` (`payment_date`),
  CONSTRAINT `payments_ibfk_1` FOREIGN KEY (`student_id`) REFERENCES `applicants` (`applicant_id`),
  CONSTRAINT `payments_ibfk_2` FOREIGN KEY (`assessment_id`) REFERENCES `assessments` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;



-- =====================================================================
--  PHASE 2: CURRICULUM MANAGEMENT (generated from website/models.py)
-- =====================================================================
-- ---- curriculum_versions -----------------------------------------
CREATE TABLE IF NOT EXISTS curriculum_versions (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	program_id VARCHAR(50) NOT NULL, 
	name VARCHAR(150) NOT NULL, 
	effective_academic_year VARCHAR(20) NOT NULL, 
	description TEXT, 
	status VARCHAR(20) NOT NULL DEFAULT 'draft', 
	is_default_for_new BOOL NOT NULL DEFAULT 0, 
	max_year_level INTEGER NOT NULL DEFAULT 4, 
	source_reference VARCHAR(255), 
	created_by VARCHAR(150), 
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP, 
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, 
	activated_by VARCHAR(150), 
	activated_at DATETIME, 
	activation_note TEXT, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_curriculum_version_name UNIQUE (program_id, name), 
	FOREIGN KEY(program_id) REFERENCES programs (program_id) ON DELETE RESTRICT,
	INDEX ix_curriculum_versions_program_id (program_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- curriculum_subjects -----------------------------------------
CREATE TABLE IF NOT EXISTS curriculum_subjects (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	curriculum_version_id INTEGER NOT NULL, 
	year_level INTEGER NOT NULL, 
	semester INTEGER NOT NULL, 
	subject_code VARCHAR(30) NOT NULL, 
	code_key VARCHAR(30) NOT NULL, 
	description VARCHAR(500) NOT NULL, 
	units NUMERIC(4, 1) NOT NULL, 
	sort_order INTEGER NOT NULL DEFAULT 0, 
	subject_id INTEGER, 
	notes VARCHAR(255), 
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP, 
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_curriculum_subject_code UNIQUE (curriculum_version_id, code_key), 
	CONSTRAINT ck_curriculum_subject_semester CHECK (semester IN (1, 2, 3)), 
	CONSTRAINT ck_curriculum_subject_year CHECK (year_level BETWEEN 1 AND 5), 
	CONSTRAINT ck_curriculum_subject_units CHECK (units >= 0), 
	FOREIGN KEY(curriculum_version_id) REFERENCES curriculum_versions (id) ON DELETE RESTRICT, 
	FOREIGN KEY(subject_id) REFERENCES subjects (id) ON DELETE RESTRICT,
	INDEX ix_curriculum_subjects_curriculum_version_id (curriculum_version_id),
	INDEX ix_curriculum_subjects_subject_id (subject_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- curriculum_prerequisites ------------------------------------
CREATE TABLE IF NOT EXISTS curriculum_prerequisites (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	curriculum_subject_id INTEGER NOT NULL, 
	kind VARCHAR(20) NOT NULL DEFAULT 'subject', 
	prerequisite_subject_id INTEGER, 
	min_year_level INTEGER, 
	min_units NUMERIC(5, 1), 
	requirement_text VARCHAR(255), 
	PRIMARY KEY (id), 
	CONSTRAINT uq_curriculum_prereq_pair UNIQUE (curriculum_subject_id, prerequisite_subject_id), 
	FOREIGN KEY(curriculum_subject_id) REFERENCES curriculum_subjects (id) ON DELETE RESTRICT, 
	FOREIGN KEY(prerequisite_subject_id) REFERENCES curriculum_subjects (id) ON DELETE RESTRICT,
	INDEX ix_curriculum_prerequisites_prerequisite_subject_id (prerequisite_subject_id),
	INDEX ix_curriculum_prerequisites_curriculum_subject_id (curriculum_subject_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- student_curricula -------------------------------------------
CREATE TABLE IF NOT EXISTS student_curricula (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	student_user_id INTEGER NOT NULL, 
	curriculum_version_id INTEGER NOT NULL, 
	assigned_by VARCHAR(150), 
	assigned_at DATETIME DEFAULT CURRENT_TIMESTAMP, 
	ended_at DATETIME, 
	reason VARCHAR(255), 
	PRIMARY KEY (id), 
	FOREIGN KEY(student_user_id) REFERENCES student_users (id) ON DELETE RESTRICT, 
	FOREIGN KEY(curriculum_version_id) REFERENCES curriculum_versions (id) ON DELETE RESTRICT,
	INDEX ix_student_curricula_curriculum_version_id (curriculum_version_id),
	INDEX ix_student_curricula_student_user_id (student_user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- curriculum_import_batches -----------------------------------
CREATE TABLE IF NOT EXISTS curriculum_import_batches (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	program_id VARCHAR(50) NOT NULL, 
	source_filename VARCHAR(255) NOT NULL, 
	source_kind VARCHAR(20) NOT NULL, 
	source_sha256 VARCHAR(64) NOT NULL, 
	status VARCHAR(20) NOT NULL DEFAULT 'pending_review', 
	target_version_id INTEGER, 
	payload MEDIUMTEXT NOT NULL, 
	summary VARCHAR(500), 
	uploaded_by VARCHAR(150), 
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP, 
	decided_by VARCHAR(150), 
	decided_at DATETIME, 
	PRIMARY KEY (id), 
	FOREIGN KEY(program_id) REFERENCES programs (program_id) ON DELETE RESTRICT, 
	FOREIGN KEY(target_version_id) REFERENCES curriculum_versions (id) ON DELETE RESTRICT,
	INDEX ix_curriculum_import_batches_program_id (program_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- curriculum_audit_log ----------------------------------------
CREATE TABLE IF NOT EXISTS curriculum_audit_log (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	curriculum_version_id INTEGER, 
	entity VARCHAR(30) NOT NULL, 
	entity_id INTEGER, 
	action VARCHAR(30) NOT NULL, 
	details TEXT, 
	performed_by VARCHAR(150), 
	performed_role VARCHAR(30), 
	performed_at DATETIME DEFAULT CURRENT_TIMESTAMP, 
	PRIMARY KEY (id),
	INDEX ix_curriculum_audit_log_curriculum_version_id (curriculum_version_id),
	INDEX ix_curriculum_audit_log_performed_at (performed_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- =====================================================================
--  PHASE 3: REGISTRATION FORMS (generated from website/models.py)
-- =====================================================================
-- ---- registration_forms ------------------------------------------
CREATE TABLE IF NOT EXISTS `registration_forms` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `student_user_id` int(11) NOT NULL,
  `applicant_id` int(11) NOT NULL,
  `academic_term_id` int(11) NOT NULL,
  `curriculum_version_id` int(11) NOT NULL,
  `program_id` varchar(50) NOT NULL,
  `year_level` int(11) NOT NULL,
  `semester` int(11) NOT NULL,
  `classification` varchar(20) NOT NULL DEFAULT 'Regular',
  `classification_reason` varchar(255) DEFAULT NULL,
  `status` varchar(20) NOT NULL DEFAULT 'draft',
  `section_id` int(11) DEFAULT NULL,
  `max_units` decimal(5,1) NOT NULL,
  `total_units` decimal(5,1) NOT NULL DEFAULT 0.0,
  `control_number` varchar(30) DEFAULT NULL,
  `notes` varchar(500) DEFAULT NULL,
  `created_by` varchar(150) DEFAULT NULL,
  `created_at` datetime DEFAULT current_timestamp(),
  `updated_at` datetime DEFAULT current_timestamp(),
  `finalized_by` varchar(150) DEFAULT NULL,
  `finalized_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_regform_student_term` (`student_user_id`,`academic_term_id`),
  KEY `program_id` (`program_id`),
  KEY `section_id` (`section_id`),
  KEY `ix_registration_forms_curriculum_version_id` (`curriculum_version_id`),
  KEY `ix_registration_forms_student_user_id` (`student_user_id`),
  KEY `ix_registration_forms_applicant_id` (`applicant_id`),
  KEY `ix_registration_forms_academic_term_id` (`academic_term_id`),
  KEY `ix_regforms_term_status` (`academic_term_id`,`status`),
  CONSTRAINT `registration_forms_ibfk_1` FOREIGN KEY (`student_user_id`) REFERENCES `student_users` (`id`),
  CONSTRAINT `registration_forms_ibfk_2` FOREIGN KEY (`applicant_id`) REFERENCES `applicants` (`applicant_id`),
  CONSTRAINT `registration_forms_ibfk_3` FOREIGN KEY (`academic_term_id`) REFERENCES `academic_terms` (`id`),
  CONSTRAINT `registration_forms_ibfk_4` FOREIGN KEY (`curriculum_version_id`) REFERENCES `curriculum_versions` (`id`),
  CONSTRAINT `registration_forms_ibfk_5` FOREIGN KEY (`program_id`) REFERENCES `programs` (`program_id`),
  CONSTRAINT `registration_forms_ibfk_6` FOREIGN KEY (`section_id`) REFERENCES `sections` (`id`),
  CONSTRAINT `ck_regform_semester` CHECK (`semester` in (1,2,3))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- registration_form_subjects ----------------------------------
CREATE TABLE IF NOT EXISTS registration_form_subjects (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	registration_form_id INTEGER NOT NULL, 
	curriculum_subject_id INTEGER NOT NULL, 
	subject_code VARCHAR(30) NOT NULL, 
	code_key VARCHAR(30) NOT NULL, 
	description VARCHAR(500) NOT NULL, 
	units NUMERIC(4, 1) NOT NULL, 
	year_level INTEGER NOT NULL, 
	semester INTEGER NOT NULL, 
	section_id INTEGER, 
	schedule_text VARCHAR(500), 
	source VARCHAR(20) NOT NULL DEFAULT 'curriculum', 
	remarks VARCHAR(255), 
	added_by VARCHAR(150), 
	added_at DATETIME DEFAULT CURRENT_TIMESTAMP, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_regform_line_code UNIQUE (registration_form_id, code_key), 
	FOREIGN KEY(registration_form_id) REFERENCES registration_forms (id) ON DELETE RESTRICT, 
	FOREIGN KEY(curriculum_subject_id) REFERENCES curriculum_subjects (id) ON DELETE RESTRICT, 
	FOREIGN KEY(section_id) REFERENCES sections (id) ON DELETE RESTRICT,
	INDEX ix_registration_form_subjects_registration_form_id (registration_form_id),
	INDEX ix_registration_form_subjects_curriculum_subject_id (curriculum_subject_id),
	INDEX ix_registration_form_subjects_section_id (section_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- registration_form_changes -----------------------------------
CREATE TABLE IF NOT EXISTS registration_form_changes (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	registration_form_id INTEGER NOT NULL, 
	action VARCHAR(30) NOT NULL, 
	subject_code VARCHAR(30), 
	details TEXT, 
	performed_by VARCHAR(150), 
	performed_role VARCHAR(30), 
	performed_at DATETIME DEFAULT CURRENT_TIMESTAMP, 
	PRIMARY KEY (id),
	INDEX ix_registration_form_changes_registration_form_id (registration_form_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- =====================================================================
--  PHASE 4: ENROLLMENT FINANCE (generated from website/models.py)
-- =====================================================================
-- ---- enrollment_assessments --------------------------------------
CREATE TABLE IF NOT EXISTS enrollment_assessments (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	registration_form_id INTEGER NOT NULL, 
	student_user_id INTEGER NOT NULL, 
	applicant_id INTEGER NOT NULL, 
	academic_term_id INTEGER NOT NULL, 
	residency VARCHAR(20) NOT NULL, 
	total_units NUMERIC(5, 1) NOT NULL, 
	total_assessment NUMERIC(12, 2) NOT NULL, 
	generated_by VARCHAR(150), 
	generated_at DATETIME DEFAULT CURRENT_TIMESTAMP, 
	regenerated_at DATETIME, 
	notes VARCHAR(500), 
	PRIMARY KEY (id), 
	CONSTRAINT uq_enrollment_assessment_term UNIQUE (student_user_id, academic_term_id), 
	UNIQUE (registration_form_id), 
	FOREIGN KEY(registration_form_id) REFERENCES registration_forms (id) ON DELETE RESTRICT, 
	FOREIGN KEY(student_user_id) REFERENCES student_users (id) ON DELETE RESTRICT, 
	FOREIGN KEY(applicant_id) REFERENCES applicants (applicant_id) ON DELETE RESTRICT, 
	FOREIGN KEY(academic_term_id) REFERENCES academic_terms (id) ON DELETE RESTRICT,
	INDEX ix_enrollment_assessments_student_user_id (student_user_id),
	INDEX ix_enrollment_assessments_academic_term_id (academic_term_id),
	INDEX ix_enrollment_assessments_applicant_id (applicant_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- enrollment_assessment_items ---------------------------------
CREATE TABLE IF NOT EXISTS `enrollment_assessment_items` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `enrollment_assessment_id` int(11) NOT NULL,
  `assessment_id` int(11) NOT NULL,
  `batch_id` int(11) DEFAULT NULL,
  `description` varchar(255) NOT NULL,
  `amount` decimal(12,2) NOT NULL,
  `adopted` tinyint(1) NOT NULL DEFAULT 0,
  `units` decimal(5,1) DEFAULT NULL,
  `rate_per_unit` decimal(12,2) DEFAULT NULL,
  `residency` varchar(20) DEFAULT NULL,
  `tuition_rate_id` int(11) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `assessment_id` (`assessment_id`),
  KEY `ix_enrollment_assessment_items_batch_id` (`batch_id`),
  KEY `ix_enrollment_assessment_items_enrollment_assessment_id` (`enrollment_assessment_id`),
  CONSTRAINT `enrollment_assessment_items_ibfk_1` FOREIGN KEY (`enrollment_assessment_id`) REFERENCES `enrollment_assessments` (`id`),
  CONSTRAINT `enrollment_assessment_items_ibfk_2` FOREIGN KEY (`assessment_id`) REFERENCES `assessments` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- payment_verifications ---------------------------------------
CREATE TABLE IF NOT EXISTS payment_verifications (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	payment_id INTEGER NOT NULL, 
	status VARCHAR(20) NOT NULL DEFAULT 'verified', 
	verified_by VARCHAR(150) NOT NULL, 
	verified_role VARCHAR(30), 
	verified_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
	notes VARCHAR(255), 
	PRIMARY KEY (id), 
	UNIQUE (payment_id), 
	FOREIGN KEY(payment_id) REFERENCES payments (id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- payment_reversals -------------------------------------------
CREATE TABLE IF NOT EXISTS payment_reversals (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	payment_id INTEGER NOT NULL, 
	reversal_payment_id INTEGER NOT NULL, 
	reason VARCHAR(255) NOT NULL, 
	reversed_by VARCHAR(150) NOT NULL, 
	reversed_role VARCHAR(30), 
	reversed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
	PRIMARY KEY (id), 
	UNIQUE (payment_id), 
	FOREIGN KEY(payment_id) REFERENCES payments (id) ON DELETE RESTRICT, 
	UNIQUE (reversal_payment_id), 
	FOREIGN KEY(reversal_payment_id) REFERENCES payments (id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- payment_submissions -----------------------------------------
CREATE TABLE IF NOT EXISTS payment_submissions (
	token VARCHAR(64) NOT NULL, 
	payment_id INTEGER, 
	submitted_by VARCHAR(150), 
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP, 
	PRIMARY KEY (token), 
	FOREIGN KEY(payment_id) REFERENCES payments (id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- finance_audit_log -------------------------------------------
CREATE TABLE IF NOT EXISTS finance_audit_log (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	action VARCHAR(40) NOT NULL, 
	applicant_id INTEGER, 
	payment_id INTEGER, 
	enrollment_assessment_id INTEGER, 
	details TEXT, 
	performed_by VARCHAR(150), 
	performed_role VARCHAR(30), 
	performed_at DATETIME DEFAULT CURRENT_TIMESTAMP, 
	PRIMARY KEY (id),
	INDEX ix_finance_audit_log_enrollment_assessment_id (enrollment_assessment_id),
	INDEX ix_finance_audit_log_performed_at (performed_at),
	INDEX ix_finance_audit_log_payment_id (payment_id),
	INDEX ix_finance_audit_log_applicant_id (applicant_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- =====================================================================
--  PHASE 5: APPROVAL CHECKLIST AND CHECK-IN (generated from website/models.py)
-- =====================================================================
-- ---- enrollment_checklist_requirements ---------------------------
CREATE TABLE IF NOT EXISTS enrollment_checklist_requirements (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	code VARCHAR(40) NOT NULL, 
	label VARCHAR(150) NOT NULL, 
	description VARCHAR(500), 
	kind VARCHAR(20) NOT NULL DEFAULT 'manual', 
	approver_roles VARCHAR(200) NOT NULL DEFAULT 'registrar,admin', 
	applies_to VARCHAR(20) NOT NULL DEFAULT 'all', 
	is_required BOOL NOT NULL DEFAULT 1, 
	is_active BOOL NOT NULL DEFAULT 1, 
	sort_order INTEGER NOT NULL DEFAULT 100, 
	updated_by VARCHAR(150), 
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, 
	PRIMARY KEY (id), 
	UNIQUE (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- enrollment_checklist_items ----------------------------------
CREATE TABLE IF NOT EXISTS enrollment_checklist_items (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	student_user_id INTEGER NOT NULL, 
	academic_term_id INTEGER NOT NULL, 
	requirement_id INTEGER NOT NULL, 
	status VARCHAR(20) NOT NULL DEFAULT 'approved', 
	notes VARCHAR(500), 
	approved_by VARCHAR(150), 
	approved_role VARCHAR(30), 
	approved_at DATETIME, 
	revoked_by VARCHAR(150), 
	revoked_at DATETIME, 
	revoke_reason VARCHAR(500), 
	PRIMARY KEY (id), 
	CONSTRAINT uq_checklist_item UNIQUE (student_user_id, academic_term_id, requirement_id), 
	FOREIGN KEY(student_user_id) REFERENCES student_users (id) ON DELETE RESTRICT, 
	FOREIGN KEY(academic_term_id) REFERENCES academic_terms (id) ON DELETE RESTRICT, 
	FOREIGN KEY(requirement_id) REFERENCES enrollment_checklist_requirements (id) ON DELETE RESTRICT,
	INDEX ix_enrollment_checklist_items_requirement_id (requirement_id),
	INDEX ix_enrollment_checklist_items_academic_term_id (academic_term_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- enrollment_checkins -----------------------------------------
CREATE TABLE IF NOT EXISTS enrollment_checkins (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	student_user_id INTEGER NOT NULL, 
	applicant_id INTEGER NOT NULL, 
	academic_term_id INTEGER NOT NULL, 
	registration_form_id INTEGER, 
	active BOOL, 
	checklist_snapshot TEXT, 
	checked_in_by VARCHAR(150) NOT NULL, 
	checked_in_role VARCHAR(30) NOT NULL, 
	checked_in_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
	undone_by VARCHAR(150), 
	undone_role VARCHAR(30), 
	undone_at DATETIME, 
	undo_reason VARCHAR(500), 
	PRIMARY KEY (id), 
	CONSTRAINT uq_checkin_active UNIQUE (student_user_id, academic_term_id, active), 
	FOREIGN KEY(student_user_id) REFERENCES student_users (id) ON DELETE RESTRICT, 
	FOREIGN KEY(applicant_id) REFERENCES applicants (applicant_id) ON DELETE RESTRICT, 
	FOREIGN KEY(academic_term_id) REFERENCES academic_terms (id) ON DELETE RESTRICT, 
	FOREIGN KEY(registration_form_id) REFERENCES registration_forms (id) ON DELETE RESTRICT,
	INDEX ix_enrollment_checkins_applicant_id (applicant_id),
	INDEX ix_enrollment_checkins_registration_form_id (registration_form_id),
	INDEX ix_enrollment_checkins_academic_term_id (academic_term_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- enrollment_audit_log ----------------------------------------
CREATE TABLE IF NOT EXISTS enrollment_audit_log (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	action VARCHAR(40) NOT NULL, 
	student_user_id INTEGER, 
	applicant_id INTEGER, 
	academic_term_id INTEGER, 
	details TEXT, 
	performed_by VARCHAR(150), 
	performed_role VARCHAR(30), 
	performed_at DATETIME DEFAULT CURRENT_TIMESTAMP, 
	PRIMARY KEY (id),
	INDEX ix_enrollment_audit_log_academic_term_id (academic_term_id),
	INDEX ix_enrollment_audit_log_applicant_id (applicant_id),
	INDEX ix_enrollment_audit_log_performed_at (performed_at),
	INDEX ix_enrollment_audit_log_student_user_id (student_user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Default enrollment checklist (same rows as migration 0006)
INSERT IGNORE INTO enrollment_checklist_requirements (code, label, description, kind, approver_roles, applies_to, is_required, is_active, sort_order, updated_by) VALUES
  ('regform', 'Registration form finalized', 'Met automatically when the registrar finalizes this term''s registration form.', 'regform', 'registrar,admin', 'all', 1, 1, 10, 'migration 0006'),
  ('documents', 'Enrollment documents reviewed', 'The registrar has checked the uploaded documents on the Documents tab.', 'manual', 'registrar,admin', 'all', 1, 1, 20, 'migration 0006'),
  ('payment', 'Accounting / enrollment payment policy', 'Met when the policy set on Enrollment Assessments is met. Under ''Accounting clearance'', Accounting gives the clearance.', 'payment', 'accounting,admin', 'all', 1, 1, 30, 'migration 0006'),
  ('dean', 'Dean approval', 'Inactive by default (removed from the review screen of the uploaded system).', 'manual', 'admin', 'all', 0, 0, 40, 'migration 0006'),
  ('president', 'President approval', 'Inactive by default (removed from the review screen of the uploaded system).', 'manual', 'admin', 'all', 0, 0, 50, 'migration 0006');


-- =====================================================================
--  PHASE 6: ENROLLMENT CONTROL NUMBERS (generated from website/models.py)
-- =====================================================================
-- ---- control_number_sequences ------------------------------------
CREATE TABLE IF NOT EXISTS control_number_sequences (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	prefix VARCHAR(10) NOT NULL DEFAULT 'PGPC', 
	year_code VARCHAR(2) NOT NULL, 
	school_year VARCHAR(9), 
	last_number INTEGER NOT NULL DEFAULT 0, 
	updated_by VARCHAR(150), 
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_control_sequence UNIQUE (prefix, year_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- control_numbers ---------------------------------------------
CREATE TABLE IF NOT EXISTS control_numbers (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	number VARCHAR(30) NOT NULL, 
	sequence_id INTEGER NOT NULL, 
	seq INTEGER NOT NULL, 
	student_user_id INTEGER NOT NULL, 
	applicant_id INTEGER NOT NULL, 
	academic_term_id INTEGER NOT NULL, 
	registration_form_id INTEGER, 
	issued_by VARCHAR(150) NOT NULL, 
	issued_role VARCHAR(30), 
	issued_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
	source VARCHAR(20) NOT NULL DEFAULT 'check_in', 
	PRIMARY KEY (id), 
	CONSTRAINT uq_control_number_term UNIQUE (student_user_id, academic_term_id), 
	CONSTRAINT uq_control_number_seq UNIQUE (sequence_id, seq), 
	UNIQUE (number), 
	FOREIGN KEY(sequence_id) REFERENCES control_number_sequences (id) ON DELETE RESTRICT, 
	FOREIGN KEY(student_user_id) REFERENCES student_users (id) ON DELETE RESTRICT, 
	FOREIGN KEY(applicant_id) REFERENCES applicants (applicant_id) ON DELETE RESTRICT, 
	FOREIGN KEY(academic_term_id) REFERENCES academic_terms (id) ON DELETE RESTRICT, 
	FOREIGN KEY(registration_form_id) REFERENCES registration_forms (id) ON DELETE RESTRICT,
	INDEX ix_control_numbers_registration_form_id (registration_form_id),
	INDEX ix_control_numbers_academic_term_id (academic_term_id),
	INDEX ix_control_numbers_applicant_id (applicant_id),
	INDEX ix_control_numbers_sequence_id (sequence_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- =====================================================================
--  PHASE 7: GRADE VISIBILITY (generated from website/models.py)
-- =====================================================================
-- ---- grade_releases ----------------------------------------------
CREATE TABLE IF NOT EXISTS grade_releases (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	academic_year VARCHAR(20) NOT NULL, 
	semester VARCHAR(50) NOT NULL, 
	program_key VARCHAR(50) NOT NULL DEFAULT '', 
	is_released BOOL NOT NULL DEFAULT 0, 
	released_by VARCHAR(150), 
	released_at DATETIME, 
	withheld_by VARCHAR(150), 
	withheld_at DATETIME, 
	reason VARCHAR(500), 
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_grade_release UNIQUE (academic_year, semester, program_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---- grade_holds -------------------------------------------------
CREATE TABLE IF NOT EXISTS grade_holds (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	student_user_id INTEGER NOT NULL, 
	academic_year VARCHAR(20) NOT NULL DEFAULT '', 
	semester VARCHAR(50) NOT NULL DEFAULT '', 
	reason VARCHAR(500) NOT NULL, 
	placed_by VARCHAR(150) NOT NULL, 
	placed_role VARCHAR(30), 
	placed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
	lifted_by VARCHAR(150), 
	lifted_at DATETIME, 
	lift_reason VARCHAR(500), 
	PRIMARY KEY (id), 
	FOREIGN KEY(student_user_id) REFERENCES student_users (id) ON DELETE RESTRICT,
	INDEX ix_grade_holds_student_user_id (student_user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- =====================================================================
--  PHASE 8: SECTION ARCHIVES (generated from website/models.py)
-- =====================================================================
-- ---- section_archives --------------------------------------------
CREATE TABLE IF NOT EXISTS section_archives (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	section_id INTEGER NOT NULL, 
	is_archived BOOL NOT NULL DEFAULT 1, 
	was_active BOOL, 
	reason VARCHAR(500) NOT NULL, 
	archived_by VARCHAR(150) NOT NULL, 
	archived_role VARCHAR(30), 
	archived_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
	restored_by VARCHAR(150), 
	restored_at DATETIME, 
	restore_reason VARCHAR(500), 
	PRIMARY KEY (id), 
	UNIQUE (section_id), 
	FOREIGN KEY(section_id) REFERENCES sections (id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- =====================================================================
--  ENROLLMENT DOWN PAYMENTS (generated from website/models.py)
-- =====================================================================
-- ---- down_payments -----------------------------------------------
CREATE TABLE IF NOT EXISTS down_payments (
	id INTEGER NOT NULL AUTO_INCREMENT, 
	payment_id INTEGER NOT NULL, 
	student_user_id INTEGER NOT NULL, 
	applicant_id INTEGER NOT NULL, 
	academic_term_id INTEGER NOT NULL, 
	amount NUMERIC(12, 2) NOT NULL, 
	status VARCHAR(20) NOT NULL DEFAULT 'held', 
	applied_assessment_id INTEGER, 
	applied_by VARCHAR(150), 
	applied_at DATETIME, 
	created_by VARCHAR(150) NOT NULL, 
	created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
	PRIMARY KEY (id), 
	UNIQUE (payment_id), 
	FOREIGN KEY(payment_id) REFERENCES payments (id) ON DELETE RESTRICT, 
	FOREIGN KEY(student_user_id) REFERENCES student_users (id) ON DELETE RESTRICT, 
	FOREIGN KEY(applicant_id) REFERENCES applicants (applicant_id) ON DELETE RESTRICT, 
	FOREIGN KEY(academic_term_id) REFERENCES academic_terms (id) ON DELETE RESTRICT, 
	FOREIGN KEY(applied_assessment_id) REFERENCES assessments (id) ON DELETE RESTRICT,
	INDEX ix_down_payments_applicant_id (applicant_id),
	INDEX ix_down_payments_student_user_id (student_user_id),
	INDEX ix_down_payments_academic_term_id (academic_term_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- =====================================================================
--  FEE DESCRIPTIONS (generated from website/models.py)
-- =====================================================================
-- ---- fee_descriptions --------------------------------------------
CREATE TABLE IF NOT EXISTS `fee_descriptions` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `name` varchar(150) NOT NULL,
  `is_active` tinyint(1) NOT NULL DEFAULT 1,
  `created_by` varchar(150) NOT NULL,
  `created_at` datetime NOT NULL DEFAULT current_timestamp(),
  `updated_by` varchar(150) DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  `amount` decimal(12,2) NOT NULL DEFAULT 0.00,
  PRIMARY KEY (`id`),
  UNIQUE KEY `name` (`name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- -----------------------------
-- Tables added after the last ledger entry (created by db.create_all() at start-up
-- too; listed here for servers where the app account cannot CREATE). Round 4.
-- -----------------------------
CREATE TABLE IF NOT EXISTS section_curricula (
	section_id INTEGER NOT NULL,
	curriculum_version_id INTEGER NOT NULL,
	updated_by VARCHAR(150),
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
	PRIMARY KEY (section_id),
	FOREIGN KEY(section_id) REFERENCES sections (id) ON DELETE CASCADE,
	FOREIGN KEY(curriculum_version_id) REFERENCES curriculum_versions (id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS teaching_load_terms (
	teaching_load_id INTEGER NOT NULL,
	semester INTEGER NOT NULL,
	curriculum_version_id INTEGER,
	PRIMARY KEY (teaching_load_id),
	FOREIGN KEY(teaching_load_id) REFERENCES teaching_loads (id) ON DELETE CASCADE,
	FOREIGN KEY(curriculum_version_id) REFERENCES curriculum_versions (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Round 4: failed sign-in / OTP / e-mail counters (website/security.py). Keys are hashes.
CREATE TABLE IF NOT EXISTS auth_throttle (
	throttle_key VARCHAR(64) NOT NULL,
	failures INTEGER NOT NULL DEFAULT 0,
	window_started DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
	locked_until DATETIME,
	PRIMARY KEY (throttle_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
--  Tables of migrations 0012 - 0040 (2026-11 / 2026-12 rounds, round I included)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `academic_term_dates` (
  `academic_term_id` int(11) NOT NULL,
  `start_date` date DEFAULT NULL,
  `end_date` date DEFAULT NULL,
  `auto_opened_at` datetime DEFAULT NULL,
  `updated_by` varchar(150) DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`academic_term_id`),
  CONSTRAINT `academic_term_dates_ibfk_1` FOREIGN KEY (`academic_term_id`) REFERENCES `academic_terms` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `applicant_addresses` (
  `applicant_id` int(11) NOT NULL,
  `region_code` varchar(12) DEFAULT NULL,
  `region_name` varchar(120) DEFAULT NULL,
  `province_code` varchar(12) DEFAULT NULL,
  `province_name` varchar(120) DEFAULT NULL,
  `city_code` varchar(12) DEFAULT NULL,
  `city_name` varchar(120) DEFAULT NULL,
  `barangay_code` varchar(12) DEFAULT NULL,
  `barangay_name` varchar(120) DEFAULT NULL,
  `street` varchar(255) DEFAULT NULL,
  `psgc_edition` varchar(40) DEFAULT NULL,
  `updated_by` varchar(150) DEFAULT NULL,
  `updated_at` datetime DEFAULT current_timestamp(),
  PRIMARY KEY (`applicant_id`),
  CONSTRAINT `applicant_addresses_ibfk_1` FOREIGN KEY (`applicant_id`) REFERENCES `applicants` (`applicant_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `archived_students` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `student_user_id` int(11) NOT NULL,
  `applicant_ids` varchar(255) DEFAULT NULL,
  `student_number` varchar(255) DEFAULT NULL,
  `student_name` varchar(255) DEFAULT NULL,
  `reason` text NOT NULL,
  `archived_by` varchar(150) DEFAULT NULL,
  `archived_role` varchar(30) DEFAULT NULL,
  `archived_at` datetime DEFAULT current_timestamp(),
  `restored_by` varchar(150) DEFAULT NULL,
  `restored_at` datetime DEFAULT NULL,
  `restore_reason` varchar(1000) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_archived_students_student_user_id` (`student_user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `cash_reconciliations` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `collection_date` date NOT NULL,
  `cashier_username` varchar(150) NOT NULL,
  `expected_cash` decimal(12,2) NOT NULL,
  `counted_cash` decimal(12,2) NOT NULL,
  `variance` decimal(12,2) NOT NULL,
  `expected_total` decimal(12,2) NOT NULL,
  `payment_count` int(11) NOT NULL,
  `notes` varchar(500) DEFAULT NULL,
  `recorded_by` varchar(150) NOT NULL,
  `recorded_role` varchar(30) NOT NULL,
  `recorded_at` datetime NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_reconciliation_day_cashier` (`collection_date`,`cashier_username`),
  KEY `ix_cash_reconciliations_collection_date` (`collection_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `class_submissions` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `academic_term_id` int(11) NOT NULL,
  `faculty_assignment_id` int(11) NOT NULL,
  `status` varchar(20) NOT NULL,
  `submitted_at` datetime DEFAULT NULL,
  `submitted_by` varchar(150) DEFAULT NULL,
  `on_extension` tinyint(1) NOT NULL DEFAULT 0,
  `formula_id` int(11) DEFAULT NULL,
  `submit_count` int(11) NOT NULL DEFAULT 0,
  `returned_at` datetime DEFAULT NULL,
  `returned_by` varchar(150) DEFAULT NULL,
  `return_reason` varchar(500) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_class_submission` (`academic_term_id`,`faculty_assignment_id`),
  KEY `formula_id` (`formula_id`),
  KEY `ix_class_submissions_faculty_assignment_id` (`faculty_assignment_id`),
  CONSTRAINT `class_submissions_ibfk_1` FOREIGN KEY (`academic_term_id`) REFERENCES `academic_terms` (`id`),
  CONSTRAINT `class_submissions_ibfk_2` FOREIGN KEY (`faculty_assignment_id`) REFERENCES `faculty_assignments` (`id`),
  CONSTRAINT `class_submissions_ibfk_3` FOREIGN KEY (`formula_id`) REFERENCES `grading_formulas` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `class_term_settings` (
  `faculty_assignment_id` int(11) NOT NULL,
  `academic_term_id` int(11) NOT NULL,
  `max_scores` text NOT NULL,
  `updated_by` varchar(150) DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`faculty_assignment_id`,`academic_term_id`),
  KEY `academic_term_id` (`academic_term_id`),
  CONSTRAINT `class_term_settings_ibfk_1` FOREIGN KEY (`faculty_assignment_id`) REFERENCES `faculty_assignments` (`id`) ON DELETE CASCADE,
  CONSTRAINT `class_term_settings_ibfk_2` FOREIGN KEY (`academic_term_id`) REFERENCES `academic_terms` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `deleted_student_archive` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `student_user_id` int(11) DEFAULT NULL,
  `applicant_ids` varchar(255) DEFAULT NULL,
  `student_number` varchar(255) DEFAULT NULL,
  `student_name` varchar(255) DEFAULT NULL,
  `reason` varchar(1000) NOT NULL,
  `had_payments` tinyint(1) NOT NULL DEFAULT 0,
  `row_counts` text DEFAULT NULL,
  `payload` longtext NOT NULL,
  `deleted_by` varchar(150) NOT NULL,
  `deleted_role` varchar(30) NOT NULL,
  `deleted_at` datetime NOT NULL DEFAULT current_timestamp(),
  PRIMARY KEY (`id`),
  KEY `ix_deleted_student_archive_student_user_id` (`student_user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `document_history` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `applicant_id` int(11) NOT NULL,
  `column_prefix` varchar(60) NOT NULL,
  `file_data` mediumblob NOT NULL,
  `filename` varchar(255) DEFAULT NULL,
  `mimetype` varchar(100) DEFAULT NULL,
  `replaced_by` varchar(150) NOT NULL,
  `replaced_role` varchar(30) DEFAULT NULL,
  `replaced_at` datetime NOT NULL DEFAULT current_timestamp(),
  PRIMARY KEY (`id`),
  KEY `ix_document_history_applicant_id` (`applicant_id`),
  CONSTRAINT `document_history_ibfk_1` FOREIGN KEY (`applicant_id`) REFERENCES `applicants` (`applicant_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `down_payment_guards` (
  `student_user_id` int(11) NOT NULL,
  `academic_term_id` int(11) NOT NULL,
  `payment_id` int(11) NOT NULL,
  `created_at` datetime NOT NULL DEFAULT current_timestamp(),
  PRIMARY KEY (`student_user_id`,`academic_term_id`),
  UNIQUE KEY `payment_id` (`payment_id`),
  KEY `academic_term_id` (`academic_term_id`),
  CONSTRAINT `down_payment_guards_ibfk_1` FOREIGN KEY (`student_user_id`) REFERENCES `student_users` (`id`) ON DELETE CASCADE,
  CONSTRAINT `down_payment_guards_ibfk_2` FOREIGN KEY (`academic_term_id`) REFERENCES `academic_terms` (`id`) ON DELETE CASCADE,
  CONSTRAINT `down_payment_guards_ibfk_3` FOREIGN KEY (`payment_id`) REFERENCES `payments` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `down_payment_requirements` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `academic_term_id` int(11) NOT NULL,
  `scope` varchar(10) NOT NULL,
  `scope_key` varchar(80) NOT NULL,
  `program_id` varchar(50) DEFAULT NULL,
  `student_user_id` int(11) DEFAULT NULL,
  `amount` decimal(12,2) NOT NULL,
  `is_active` tinyint(1) NOT NULL DEFAULT 1,
  `notes` varchar(255) DEFAULT NULL,
  `created_by` varchar(150) NOT NULL,
  `created_at` datetime NOT NULL DEFAULT current_timestamp(),
  `updated_by` varchar(150) DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_dp_requirement_target` (`academic_term_id`,`scope_key`),
  KEY `ix_down_payment_requirements_student_user_id` (`student_user_id`),
  KEY `ix_down_payment_requirements_program_id` (`program_id`),
  KEY `ix_down_payment_requirements_academic_term_id` (`academic_term_id`),
  CONSTRAINT `down_payment_requirements_ibfk_1` FOREIGN KEY (`academic_term_id`) REFERENCES `academic_terms` (`id`),
  CONSTRAINT `down_payment_requirements_ibfk_2` FOREIGN KEY (`program_id`) REFERENCES `programs` (`program_id`),
  CONSTRAINT `down_payment_requirements_ibfk_3` FOREIGN KEY (`student_user_id`) REFERENCES `student_users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `down_payment_rules` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `target_year` varchar(50) NOT NULL DEFAULT 'All',
  `semester` varchar(50) NOT NULL DEFAULT 'All',
  `course` varchar(255) NOT NULL DEFAULT 'All',
  `year_level` varchar(50) NOT NULL DEFAULT 'All',
  `amount` decimal(12,2) NOT NULL,
  `is_active` tinyint(1) NOT NULL DEFAULT 1,
  `created_by` varchar(150) DEFAULT NULL,
  `created_at` datetime NOT NULL DEFAULT current_timestamp(),
  `updated_by` varchar(150) DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `enrollment_overrides` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `checkin_id` int(11) NOT NULL,
  `student_user_id` int(11) NOT NULL,
  `applicant_id` int(11) NOT NULL,
  `academic_term_id` int(11) NOT NULL,
  `registrar_user_id` int(11) DEFAULT NULL,
  `registrar_name` varchar(150) NOT NULL,
  `registrar_role` varchar(30) NOT NULL,
  `reason` varchar(1000) NOT NULL,
  `incomplete_items` text NOT NULL,
  `created_at` datetime NOT NULL DEFAULT current_timestamp(),
  PRIMARY KEY (`id`),
  UNIQUE KEY `checkin_id` (`checkin_id`),
  KEY `ix_enrollment_overrides_applicant_id` (`applicant_id`),
  KEY `ix_enrollment_overrides_registrar_user_id` (`registrar_user_id`),
  KEY `ix_enrollment_overrides_student_user_id` (`student_user_id`),
  KEY `ix_enrollment_overrides_academic_term_id` (`academic_term_id`),
  CONSTRAINT `enrollment_overrides_ibfk_1` FOREIGN KEY (`checkin_id`) REFERENCES `enrollment_checkins` (`id`),
  CONSTRAINT `enrollment_overrides_ibfk_2` FOREIGN KEY (`student_user_id`) REFERENCES `student_users` (`id`),
  CONSTRAINT `enrollment_overrides_ibfk_3` FOREIGN KEY (`applicant_id`) REFERENCES `applicants` (`applicant_id`),
  CONSTRAINT `enrollment_overrides_ibfk_4` FOREIGN KEY (`academic_term_id`) REFERENCES `academic_terms` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `enrollment_returns` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `applicant_id` int(11) NOT NULL,
  `student_user_id` int(11) NOT NULL,
  `academic_term_id` int(11) NOT NULL,
  `reason` varchar(1000) NOT NULL,
  `program_choice` varchar(255) DEFAULT NULL,
  `year_level` varchar(50) DEFAULT NULL,
  `section_id` int(11) DEFAULT NULL,
  `regform_reopened` tinyint(1) NOT NULL DEFAULT 0,
  `returned_by` varchar(150) NOT NULL,
  `returned_role` varchar(30) NOT NULL,
  `returned_at` datetime NOT NULL DEFAULT current_timestamp(),
  PRIMARY KEY (`id`),
  KEY `ix_enrollment_returns_applicant_id` (`applicant_id`),
  KEY `ix_enrollment_returns_academic_term_id` (`academic_term_id`),
  KEY `ix_enrollment_returns_student_user_id` (`student_user_id`),
  CONSTRAINT `enrollment_returns_ibfk_1` FOREIGN KEY (`applicant_id`) REFERENCES `applicants` (`applicant_id`),
  CONSTRAINT `enrollment_returns_ibfk_2` FOREIGN KEY (`student_user_id`) REFERENCES `student_users` (`id`),
  CONSTRAINT `enrollment_returns_ibfk_3` FOREIGN KEY (`academic_term_id`) REFERENCES `academic_terms` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `financial_exceptions` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `exception_type` varchar(30) NOT NULL,
  `student_user_id` int(11) NOT NULL,
  `applicant_id` int(11) NOT NULL,
  `academic_term_id` int(11) NOT NULL,
  `enrollment_assessment_id` int(11) DEFAULT NULL,
  `assessment_id` int(11) DEFAULT NULL,
  `amount` decimal(12,2) NOT NULL,
  `reason` varchar(1000) NOT NULL,
  `period_start` date DEFAULT NULL,
  `period_end` date DEFAULT NULL,
  `status` varchar(20) NOT NULL DEFAULT 'active',
  `authorized_by` varchar(150) NOT NULL,
  `authorized_role` varchar(30) NOT NULL,
  `authorized_user_id` int(11) DEFAULT NULL,
  `approved_at` datetime NOT NULL,
  `credit_payment_id` int(11) DEFAULT NULL,
  `override_id` int(11) DEFAULT NULL,
  `closed_by` varchar(150) DEFAULT NULL,
  `closed_at` datetime DEFAULT NULL,
  `close_reason` varchar(500) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `enrollment_assessment_id` (`enrollment_assessment_id`),
  KEY `assessment_id` (`assessment_id`),
  KEY `credit_payment_id` (`credit_payment_id`),
  KEY `override_id` (`override_id`),
  KEY `ix_financial_exceptions_status` (`status`),
  KEY `ix_financial_exceptions_exception_type` (`exception_type`),
  KEY `ix_financial_exceptions_academic_term_id` (`academic_term_id`),
  KEY `ix_financial_exceptions_applicant_id` (`applicant_id`),
  KEY `ix_financial_exceptions_student_user_id` (`student_user_id`),
  CONSTRAINT `financial_exceptions_ibfk_1` FOREIGN KEY (`student_user_id`) REFERENCES `student_users` (`id`),
  CONSTRAINT `financial_exceptions_ibfk_2` FOREIGN KEY (`applicant_id`) REFERENCES `applicants` (`applicant_id`),
  CONSTRAINT `financial_exceptions_ibfk_3` FOREIGN KEY (`academic_term_id`) REFERENCES `academic_terms` (`id`),
  CONSTRAINT `financial_exceptions_ibfk_4` FOREIGN KEY (`enrollment_assessment_id`) REFERENCES `enrollment_assessments` (`id`),
  CONSTRAINT `financial_exceptions_ibfk_5` FOREIGN KEY (`assessment_id`) REFERENCES `assessments` (`id`),
  CONSTRAINT `financial_exceptions_ibfk_6` FOREIGN KEY (`credit_payment_id`) REFERENCES `payments` (`id`),
  CONSTRAINT `financial_exceptions_ibfk_7` FOREIGN KEY (`override_id`) REFERENCES `enrollment_overrides` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `form_drafts` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `student_user_id` int(11) NOT NULL,
  `form_key` varchar(40) NOT NULL,
  `applicant_id` int(11) DEFAULT NULL,
  `data` text NOT NULL,
  `revision` int(11) NOT NULL DEFAULT 1,
  `updated_at` datetime NOT NULL DEFAULT current_timestamp(),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_form_draft` (`student_user_id`,`form_key`),
  KEY `applicant_id` (`applicant_id`),
  CONSTRAINT `form_drafts_ibfk_1` FOREIGN KEY (`student_user_id`) REFERENCES `student_users` (`id`) ON DELETE CASCADE,
  CONSTRAINT `form_drafts_ibfk_2` FOREIGN KEY (`applicant_id`) REFERENCES `applicants` (`applicant_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `form_field_settings` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `form_key` varchar(30) NOT NULL,
  `field_key` varchar(80) NOT NULL,
  `is_visible` tinyint(1) NOT NULL DEFAULT 1,
  `is_required` tinyint(1) NOT NULL DEFAULT 0,
  `is_editable` tinyint(1) NOT NULL DEFAULT 1,
  `sort_order` int(11) NOT NULL DEFAULT 0,
  `updated_by` varchar(150) DEFAULT NULL,
  `updated_at` datetime DEFAULT current_timestamp(),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_form_field` (`form_key`,`field_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `grade_extensions` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `academic_term_id` int(11) NOT NULL,
  `user_id` int(11) NOT NULL,
  `until` datetime NOT NULL,
  `reason` varchar(500) NOT NULL,
  `created_by` varchar(150) NOT NULL,
  `created_at` datetime NOT NULL DEFAULT current_timestamp(),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_grade_extension` (`academic_term_id`,`user_id`),
  KEY `user_id` (`user_id`),
  CONSTRAINT `grade_extensions_ibfk_1` FOREIGN KEY (`academic_term_id`) REFERENCES `academic_terms` (`id`) ON DELETE CASCADE,
  CONSTRAINT `grade_extensions_ibfk_2` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `grade_terms` (
  `grade_id` int(11) NOT NULL,
  `academic_term_id` int(11) NOT NULL,
  `student_id` int(11) NOT NULL,
  `subject_id` int(11) NOT NULL,
  `faculty_id` int(11) NOT NULL,
  `section_id` int(11) DEFAULT NULL,
  `linked_by` varchar(150) NOT NULL,
  `linked_at` datetime NOT NULL DEFAULT current_timestamp(),
  PRIMARY KEY (`grade_id`),
  UNIQUE KEY `uq_grade_term_row` (`academic_term_id`,`faculty_id`,`subject_id`,`section_id`,`student_id`),
  KEY `ix_grade_terms_student_id` (`student_id`),
  CONSTRAINT `grade_terms_ibfk_1` FOREIGN KEY (`grade_id`) REFERENCES `grades` (`id`) ON DELETE CASCADE,
  CONSTRAINT `grade_terms_ibfk_2` FOREIGN KEY (`academic_term_id`) REFERENCES `academic_terms` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `grade_windows` (
  `academic_term_id` int(11) NOT NULL,
  `is_open` tinyint(1) NOT NULL DEFAULT 0,
  `deadline` datetime DEFAULT NULL,
  `updated_by` varchar(150) DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`academic_term_id`),
  CONSTRAINT `grade_windows_ibfk_1` FOREIGN KEY (`academic_term_id`) REFERENCES `academic_terms` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `grading_formulas` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `version_no` int(11) NOT NULL,
  `effective_term_id` int(11) DEFAULT NULL,
  `definition` text NOT NULL,
  `reason` varchar(500) DEFAULT NULL,
  `created_by` varchar(150) NOT NULL,
  `created_at` datetime NOT NULL DEFAULT current_timestamp(),
  PRIMARY KEY (`id`),
  UNIQUE KEY `version_no` (`version_no`),
  KEY `effective_term_id` (`effective_term_id`),
  CONSTRAINT `grading_formulas_ibfk_1` FOREIGN KEY (`effective_term_id`) REFERENCES `academic_terms` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `payment_revisions` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `original_payment_id` int(11) NOT NULL,
  `reversal_payment_id` int(11) NOT NULL,
  `new_payment_id` int(11) NOT NULL,
  `previous_amount` decimal(12,2) NOT NULL,
  `revised_amount` decimal(12,2) NOT NULL,
  `reason` varchar(255) NOT NULL,
  `revised_by` varchar(150) NOT NULL,
  `revised_role` varchar(30) DEFAULT NULL,
  `revised_at` datetime NOT NULL DEFAULT current_timestamp(),
  PRIMARY KEY (`id`),
  UNIQUE KEY `original_payment_id` (`original_payment_id`),
  UNIQUE KEY `reversal_payment_id` (`reversal_payment_id`),
  UNIQUE KEY `new_payment_id` (`new_payment_id`),
  CONSTRAINT `payment_revisions_ibfk_1` FOREIGN KEY (`original_payment_id`) REFERENCES `payments` (`id`),
  CONSTRAINT `payment_revisions_ibfk_2` FOREIGN KEY (`reversal_payment_id`) REFERENCES `payments` (`id`),
  CONSTRAINT `payment_revisions_ibfk_3` FOREIGN KEY (`new_payment_id`) REFERENCES `payments` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `receipt_number_guards` (
  `receipt_number` varchar(50) NOT NULL,
  `created_by` varchar(150) DEFAULT NULL,
  `created_at` datetime DEFAULT current_timestamp(),
  PRIMARY KEY (`receipt_number`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `regform_post_checkin_changes` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `registration_form_id` int(11) NOT NULL,
  `student_user_id` int(11) NOT NULL,
  `academic_term_id` int(11) NOT NULL,
  `reason` varchar(1000) NOT NULL,
  `units_before` decimal(5,1) DEFAULT NULL,
  `assessment_before` decimal(12,2) DEFAULT NULL,
  `reopened_by` varchar(150) NOT NULL,
  `reopened_role` varchar(30) DEFAULT NULL,
  `reopened_at` datetime NOT NULL DEFAULT current_timestamp(),
  `units_after` decimal(5,1) DEFAULT NULL,
  `assessment_after` decimal(12,2) DEFAULT NULL,
  `resolved_by` varchar(150) DEFAULT NULL,
  `resolved_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_regform_post_checkin_changes_registration_form_id` (`registration_form_id`),
  KEY `ix_regform_post_checkin_changes_student_user_id` (`student_user_id`),
  KEY `ix_regform_post_checkin_changes_academic_term_id` (`academic_term_id`),
  CONSTRAINT `regform_post_checkin_changes_ibfk_1` FOREIGN KEY (`registration_form_id`) REFERENCES `registration_forms` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `sa_fee_waivers` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `student_user_id` int(11) NOT NULL,
  `academic_term_id` int(11) NOT NULL,
  `student_assistant_id` int(11) DEFAULT NULL,
  `assessment_id` int(11) NOT NULL,
  `payment_id` int(11) NOT NULL,
  `amount` decimal(10,2) NOT NULL,
  `status` varchar(20) NOT NULL DEFAULT 'active',
  `source` varchar(30) NOT NULL DEFAULT 'auto',
  `created_by` varchar(150) DEFAULT NULL,
  `created_at` datetime DEFAULT current_timestamp(),
  `reversal_payment_id` int(11) DEFAULT NULL,
  `reversed_by` varchar(150) DEFAULT NULL,
  `reversed_at` datetime DEFAULT NULL,
  `reverse_reason` varchar(255) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `payment_id` (`payment_id`),
  KEY `ix_sa_fee_waivers_academic_term_id` (`academic_term_id`),
  KEY `ix_sa_fee_waivers_assessment_id` (`assessment_id`),
  KEY `ix_sa_fee_waivers_student_user_id` (`student_user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `section_assignment_batch_items` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `batch_id` int(11) NOT NULL,
  `applicant_id` int(11) NOT NULL,
  `old_section_id` int(11) DEFAULT NULL,
  `new_section_id` int(11) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_section_assignment_batch_items_applicant_id` (`applicant_id`),
  KEY `ix_section_assignment_batch_items_batch_id` (`batch_id`),
  CONSTRAINT `section_assignment_batch_items_ibfk_1` FOREIGN KEY (`batch_id`) REFERENCES `section_assignment_batches` (`id`),
  CONSTRAINT `section_assignment_batch_items_ibfk_2` FOREIGN KEY (`applicant_id`) REFERENCES `applicants` (`applicant_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `section_assignment_batches` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `program_id` varchar(50) NOT NULL,
  `year_level` int(11) NOT NULL,
  `academic_term_id` int(11) NOT NULL,
  `method` varchar(20) NOT NULL,
  `target` varchar(20) NOT NULL DEFAULT 'even',
  `seed` bigint(20) DEFAULT NULL,
  `created_by` varchar(150) NOT NULL,
  `created_role` varchar(30) NOT NULL,
  `created_at` datetime NOT NULL DEFAULT current_timestamp(),
  `undone_by` varchar(150) DEFAULT NULL,
  `undone_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `academic_term_id` (`academic_term_id`),
  KEY `ix_sab_scope` (`program_id`,`year_level`,`academic_term_id`),
  CONSTRAINT `section_assignment_batches_ibfk_1` FOREIGN KEY (`program_id`) REFERENCES `programs` (`program_id`),
  CONSTRAINT `section_assignment_batches_ibfk_2` FOREIGN KEY (`academic_term_id`) REFERENCES `academic_terms` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `section_assignment_snapshots` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `batch_id` int(11) NOT NULL,
  `applicant_id` int(11) NOT NULL,
  `data` text NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_section_batch_snapshot` (`batch_id`,`applicant_id`),
  KEY `ix_section_assignment_snapshots_applicant_id` (`applicant_id`),
  CONSTRAINT `section_assignment_snapshots_ibfk_1` FOREIGN KEY (`batch_id`) REFERENCES `section_assignment_batches` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `status_snapshots` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `batch_id` varchar(36) NOT NULL,
  `applicant_id` int(11) NOT NULL,
  `student_user_id` int(11) DEFAULT NULL,
  `new_status` varchar(50) NOT NULL,
  `prev_status` varchar(50) DEFAULT NULL,
  `prev_decision_date` datetime DEFAULT NULL,
  `prev_section_id` int(11) DEFAULT NULL,
  `prev_section_permanent` tinyint(1) DEFAULT NULL,
  `prev_original_status` varchar(50) DEFAULT NULL,
  `prev_original_term` varchar(100) DEFAULT NULL,
  `academic_term_id` int(11) DEFAULT NULL,
  `record_term_id` int(11) DEFAULT NULL,
  `had_term_record` tinyint(1) NOT NULL,
  `prev_term_record_status` varchar(50) DEFAULT NULL,
  `had_active_checkin` tinyint(1) NOT NULL,
  `reason` varchar(500) DEFAULT NULL,
  `created_by` varchar(150) NOT NULL,
  `created_role` varchar(30) DEFAULT NULL,
  `created_at` datetime NOT NULL DEFAULT current_timestamp(),
  `undone_by` varchar(150) DEFAULT NULL,
  `undone_at` datetime DEFAULT NULL,
  `undo_result` varchar(50) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_status_snapshots_academic_term_id` (`academic_term_id`),
  KEY `ix_status_snapshots_batch_id` (`batch_id`),
  KEY `ix_status_snapshots_student_user_id` (`student_user_id`),
  KEY `ix_status_snapshots_applicant_id` (`applicant_id`),
  CONSTRAINT `status_snapshots_ibfk_1` FOREIGN KEY (`applicant_id`) REFERENCES `applicants` (`applicant_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `student_assistants` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `student_user_id` int(11) NOT NULL,
  `academic_term_id` int(11) NOT NULL,
  `is_active` tinyint(1) NOT NULL DEFAULT 1,
  `remarks` varchar(255) DEFAULT NULL,
  `created_by` varchar(150) DEFAULT NULL,
  `created_at` datetime DEFAULT current_timestamp(),
  `updated_by` varchar(150) DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_sa_student_term` (`student_user_id`,`academic_term_id`),
  KEY `ix_student_assistants_student_user_id` (`student_user_id`),
  KEY `ix_student_assistants_academic_term_id` (`academic_term_id`),
  CONSTRAINT `student_assistants_ibfk_1` FOREIGN KEY (`student_user_id`) REFERENCES `student_users` (`id`),
  CONSTRAINT `student_assistants_ibfk_2` FOREIGN KEY (`academic_term_id`) REFERENCES `academic_terms` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `tuition_unit_rates` (
  `id` int(11) NOT NULL AUTO_INCREMENT,
  `academic_year` varchar(50) DEFAULT NULL,
  `semester` varchar(50) DEFAULT NULL,
  `program_id` varchar(50) DEFAULT NULL,
  `residency` enum('resident','non_resident') NOT NULL,
  `rate_per_unit` decimal(12,2) NOT NULL,
  `is_active` tinyint(1) NOT NULL DEFAULT 1,
  `created_by` varchar(150) DEFAULT NULL,
  `created_at` datetime DEFAULT current_timestamp(),
  `updated_by` varchar(150) DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  `active_key` varchar(200) GENERATED ALWAYS AS (case when `is_active` = 1 then concat(coalesce(`academic_year`,'*'),'|',coalesce(`semester`,'*'),'|',coalesce(`program_id`,'*'),'|',`residency`) else NULL end) STORED,
  PRIMARY KEY (`id`),
  UNIQUE KEY `active_key` (`active_key`),
  KEY `ix_tuition_unit_rates_program_id` (`program_id`),
  CONSTRAINT `tuition_unit_rates_ibfk_1` FOREIGN KEY (`program_id`) REFERENCES `programs` (`program_id`),
  CONSTRAINT `ck_tuition_rate_positive` CHECK (`rate_per_unit` > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 2026-12-I
CREATE TABLE IF NOT EXISTS `grade_edit_audit` (
  `id` int NOT NULL AUTO_INCREMENT,
  `grade_id` int NOT NULL,
  `student_id` int NOT NULL,
  `faculty_id` int NOT NULL,
  `subject_id` int NOT NULL,
  `academic_term_id` int DEFAULT NULL,
  `editor_id` int DEFAULT NULL,
  `editor_name` varchar(150) NOT NULL,
  `editor_role` varchar(30) DEFAULT NULL,
  `class_status` varchar(20) DEFAULT NULL,
  `cause` varchar(20) NOT NULL,
  `reason` varchar(500) NOT NULL,
  `before_json` text NOT NULL,
  `after_json` text NOT NULL,
  `created_at` datetime NOT NULL DEFAULT current_timestamp(),
  PRIMARY KEY (`id`),
  KEY `ix_grade_edit_audit_student` (`student_id`,`created_at`),
  KEY `ix_grade_edit_audit_grade_id` (`grade_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `grading_formula_overrides` (
  `id` int NOT NULL AUTO_INCREMENT,
  `faculty_id` int NOT NULL,
  `version_no` int NOT NULL,
  `effective_term_id` int NOT NULL,
  `definition` text,
  `reason` varchar(500) NOT NULL,
  `created_by` varchar(150) NOT NULL,
  `created_at` datetime NOT NULL DEFAULT current_timestamp(),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_formula_override` (`faculty_id`,`version_no`),
  KEY `effective_term_id` (`effective_term_id`),
  KEY `ix_grading_formula_overrides_faculty_id` (`faculty_id`),
  CONSTRAINT `grading_formula_overrides_ibfk_1` FOREIGN KEY (`faculty_id`) REFERENCES `users` (`id`) ON DELETE RESTRICT,
  CONSTRAINT `grading_formula_overrides_ibfk_2` FOREIGN KEY (`effective_term_id`) REFERENCES `academic_terms` (`id`) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `submission_formula_overrides` (
  `class_submission_id` int NOT NULL,
  `override_id` int NOT NULL,
  PRIMARY KEY (`class_submission_id`),
  KEY `override_id` (`override_id`),
  CONSTRAINT `submission_formula_overrides_ibfk_1` FOREIGN KEY (`class_submission_id`) REFERENCES `class_submissions` (`id`) ON DELETE CASCADE,
  CONSTRAINT `submission_formula_overrides_ibfk_2` FOREIGN KEY (`override_id`) REFERENCES `grading_formula_overrides` (`id`) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- faculty_duties (0041): consultation hours, advising class and assignments without a class of a teacher's load sheet
CREATE TABLE IF NOT EXISTS `faculty_duties` (
  `id` int NOT NULL AUTO_INCREMENT,
  `user_id` int NOT NULL,
  `school_year` varchar(9) NOT NULL,
  `semester` int NOT NULL,
  `kind` varchar(20) NOT NULL,
  `title` varchar(200) DEFAULT NULL,
  `days` varchar(60) DEFAULT NULL,
  `time_start` time DEFAULT NULL,
  `time_end` time DEFAULT NULL,
  `section` varchar(50) DEFAULT NULL,
  `units` decimal(4,1) DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `ix_faculty_duties_user_id` (`user_id`),
  CONSTRAINT `faculty_duties_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- dean_programs (0042): the programs each dean holds, chosen in User Management
CREATE TABLE IF NOT EXISTS `dean_programs` (
  `user_id` int NOT NULL,
  `program_id` varchar(50) NOT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`user_id`, `program_id`),
  KEY `ix_dean_programs_program_id` (`program_id`),
  CONSTRAINT `dean_programs_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE,
  CONSTRAINT `dean_programs_ibfk_2` FOREIGN KEY (`program_id`) REFERENCES `programs` (`program_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Lecture / Laboratory grading sheets (0044): the sheet of a curriculum subject, the lab scores of a class-record row,
-- and the sheet a class was submitted with
CREATE TABLE IF NOT EXISTS `subject_grading_types` (
  `curriculum_subject_id` int NOT NULL,
  `grading_type` varchar(10) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'lecture',
  `updated_by` varchar(150) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`curriculum_subject_id`),
  CONSTRAINT `subject_grading_types_ibfk_1` FOREIGN KEY (`curriculum_subject_id`) REFERENCES `curriculum_subjects` (`id`) ON DELETE CASCADE,
  CONSTRAINT `ck_subject_grading_type` CHECK ((`grading_type` in ('lecture','lab')))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `grade_lab_scores` (
  `grade_id` int NOT NULL,
  `p_lab1` float DEFAULT NULL,
  `p_lab2` float DEFAULT NULL,
  `p_lab3` float DEFAULT NULL,
  `p_prac` float DEFAULT NULL,
  `m_lab1` float DEFAULT NULL,
  `m_lab2` float DEFAULT NULL,
  `m_lab3` float DEFAULT NULL,
  `m_prac` float DEFAULT NULL,
  `f_lab1` float DEFAULT NULL,
  `f_lab2` float DEFAULT NULL,
  `f_lab3` float DEFAULT NULL,
  `f_prac` float DEFAULT NULL,
  PRIMARY KEY (`grade_id`),
  CONSTRAINT `grade_lab_scores_ibfk_1` FOREIGN KEY (`grade_id`) REFERENCES `grades` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `submission_grading_types` (
  `class_submission_id` int NOT NULL,
  `grading_type` varchar(10) COLLATE utf8mb4_unicode_ci NOT NULL,
  PRIMARY KEY (`class_submission_id`),
  CONSTRAINT `submission_grading_types_ibfk_1` FOREIGN KEY (`class_submission_id`) REFERENCES `class_submissions` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- the 6th Finals activity of the school's Lecture grading sheet (0045)
CREATE TABLE IF NOT EXISTS `grade_extra_scores` (
  `grade_id` int NOT NULL,
  `f_act6` float DEFAULT NULL,
  PRIMARY KEY (`grade_id`),
  CONSTRAINT `grade_extra_scores_ibfk_1` FOREIGN KEY (`grade_id`) REFERENCES `grades` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Automatic Assign on the section schedule (0046): the day a subject is fixed to in a program
CREATE TABLE IF NOT EXISTS `auto_schedule_fixed_days` (
  `program_id` varchar(50) COLLATE utf8mb4_unicode_ci NOT NULL,
  `code_key` varchar(30) COLLATE utf8mb4_unicode_ci NOT NULL,
  `day` varchar(10) COLLATE utf8mb4_unicode_ci NOT NULL,
  `updated_by` varchar(150) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`program_id`,`code_key`),
  CONSTRAINT `auto_schedule_fixed_days_ibfk_1` FOREIGN KEY (`program_id`) REFERENCES `programs` (`program_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Automatic Assign phase 2 (0047): each saved run (settings, undo) and the classes it created
CREATE TABLE IF NOT EXISTS `auto_schedule_runs` (
  `id` int NOT NULL AUTO_INCREMENT,
  `program_id` varchar(50) COLLATE utf8mb4_unicode_ci NOT NULL,
  `section` varchar(20) COLLATE utf8mb4_unicode_ci NOT NULL,
  `school_year` varchar(9) COLLATE utf8mb4_unicode_ci NOT NULL,
  `semester` int NOT NULL,
  `settings` text COLLATE utf8mb4_unicode_ci NOT NULL,
  `created_by` varchar(150) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `created_at` datetime NOT NULL,
  `undone_at` datetime DEFAULT NULL,
  `undone_by` varchar(150) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `program_id` (`program_id`),
  KEY `ix_auto_schedule_runs_section` (`section`,`school_year`,`semester`),
  CONSTRAINT `auto_schedule_runs_ibfk_1` FOREIGN KEY (`program_id`) REFERENCES `programs` (`program_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `auto_schedule_run_loads` (
  `run_id` int NOT NULL,
  `teaching_load_id` int NOT NULL,
  PRIMARY KEY (`run_id`,`teaching_load_id`),
  KEY `ix_auto_schedule_run_loads_teaching_load_id` (`teaching_load_id`),
  CONSTRAINT `auto_schedule_run_loads_ibfk_1` FOREIGN KEY (`run_id`) REFERENCES `auto_schedule_runs` (`id`) ON DELETE CASCADE,
  CONSTRAINT `auto_schedule_run_loads_ibfk_2` FOREIGN KEY (`teaching_load_id`) REFERENCES `teaching_loads` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Class attendance (0050): the meeting dates of a class in a term and each student's mark (P / A / L / E)
CREATE TABLE IF NOT EXISTS `attendance_sessions` (
  `id` int NOT NULL AUTO_INCREMENT,
  `faculty_assignment_id` int NOT NULL,
  `school_year` varchar(20) COLLATE utf8mb4_unicode_ci NOT NULL,
  `semester` int NOT NULL,
  `meeting_date` date NOT NULL,
  `created_by` varchar(150) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `created_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_attendance_sessions_class_date` (`faculty_assignment_id`,`school_year`,`semester`,`meeting_date`),
  CONSTRAINT `attendance_sessions_ibfk_1` FOREIGN KEY (`faculty_assignment_id`) REFERENCES `faculty_assignments` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `attendance_marks` (
  `session_id` int NOT NULL,
  `student_id` int NOT NULL,
  `status` varchar(1) COLLATE utf8mb4_unicode_ci NOT NULL,
  `updated_by` varchar(150) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`session_id`,`student_id`),
  KEY `ix_attendance_marks_student_id` (`student_id`),
  CONSTRAINT `attendance_marks_ibfk_1` FOREIGN KEY (`session_id`) REFERENCES `attendance_sessions` (`id`) ON DELETE CASCADE,
  CONSTRAINT `attendance_marks_ibfk_2` FOREIGN KEY (`student_id`) REFERENCES `applicants` (`applicant_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
--  Schema migration ledger (website/schema_migrations.py).
--  A database built from THIS file already contains every change below, so
--  they are recorded as applied. Existing databases: python scripts/migrate.py
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS schema_migrations (
	id VARCHAR(100) NOT NULL PRIMARY KEY,
	description VARCHAR(500),
	applied_at DATETIME NOT NULL
) DEFAULT CHARSET=utf8mb4;
INSERT IGNORE INTO schema_migrations (id, description, applied_at) VALUES
  ('0001_enrollment_shs_document_columns', 'built into full.sql', NOW()),
  ('0002_document_columns_mediumblob', 'built into full.sql', NOW()),
  ('0003_curriculum_management', 'built into full.sql', NOW()),
  ('0004_registration_forms', 'built into full.sql', NOW()),
  ('0005_enrollment_finance', 'built into full.sql', NOW()),
  ('0006_enrollment_checkin', 'built into full.sql', NOW()),
  ('0007_control_numbers', 'built into full.sql', NOW()),
  ('0008_grade_visibility', 'built into full.sql', NOW()),
  ('0009_section_archives', 'built into full.sql', NOW()),
  ('0010_down_payments', 'built into full.sql', NOW()),
  ('0011_fee_descriptions', 'built into full.sql', NOW()),
  ('0012_audit_2026_integrity', 'built into full.sql', NOW()),
  ('0013_round2_messages_indexes', 'built into full.sql', NOW()),
  ('0014_registrar_enrollment_override', 'built into full.sql', NOW()),
  ('0015_fee_rule_status', 'built into full.sql', NOW()),
  ('0016_dp_requirements_exceptions_reconciliation', 'built into full.sql', NOW()),
  ('0017_fee_description_amount', 'built into full.sql', NOW()),
  ('0018_down_payment_rules', 'built into full.sql', NOW()),
  ('0019_enrollment_returns', 'built into full.sql', NOW()),
  ('0020_section_assignment_batches', 'built into full.sql', NOW()),
  ('0021_tuition_unit_rates', 'built into full.sql', NOW()),
  ('0022_deactivate_tuition_fee_rules', 'built into full.sql', NOW()),
  ('0023_down_payment_checklist_line', 'built into full.sql', NOW()),
  ('0024_form_field_settings', 'built into full.sql', NOW()),
  ('0025_student_assistants', 'built into full.sql', NOW()),
  ('0026_address_psgc', 'built into full.sql', NOW()),
  ('0027_deleted_student_archive', 'built into full.sql', NOW()),
  ('0028_regform_post_checkin_flag', 'built into full.sql', NOW()),
  ('0030_sa_fee_waivers_and_cr_effective_date', 'built into full.sql', NOW()),
  ('0031_archived_students', 'built into full.sql', NOW()),
  ('0032_receipt_number_guards', 'built into full.sql', NOW()),
  ('0033_status_snapshots', 'built into full.sql', NOW()),
  ('0034_academic_term_dates', 'built into full.sql', NOW()),
  ('0035_grade_terms', 'built into full.sql', NOW()),
  ('0036_grading_formulas', 'built into full.sql', NOW()),
  ('0037_grade_submission', 'built into full.sql', NOW()),
  ('0038_section_assignment_snapshots', 'built into full.sql', NOW()),
  ('0039_grade_edit_audit', 'built into full.sql', NOW()),
  ('0040_grading_formula_overrides', 'built into full.sql', NOW()),
  ('0041_faculty_duties', 'built into full.sql', NOW()),
  ('0042_dean_programs', 'built into full.sql', NOW()),
  ('0043_program_codes', 'built into full.sql', NOW()),
  ('0044_lab_grading', 'built into full.sql', NOW()),
  ('0045_grade_extra_scores', 'built into full.sql', NOW()),
  ('0046_auto_schedule_fixed_days', 'built into full.sql', NOW()),
  ('0047_auto_schedule_runs', 'built into full.sql', NOW()),
  ('0050_class_attendance', 'built into full.sql', NOW());

SET FOREIGN_KEY_CHECKS = 1;

-- =====================================================================
--  SEED DATA  (content + switches used by Admin -> Manage Content)
--  Placeholders marked -- EDIT should be changed to real PGPC values.
-- =====================================================================
START TRANSACTION;

-- =========================================================
-- PAGE CONTENT (text fields)
-- =========================================================
INSERT INTO page_content (content_key, content_value) VALUES
-- Contact page / footer contact
('contact_email',        'polytechniccollegepadregarcia@gmail.com'),
('contact_phone',        '(+63) 000 000 0000'),          -- EDIT
('contact_address',      'Padre Garcia, Batangas, Philippines'),
('contact_hours',        'Monday - Friday, 8:00 AM - 5:00 PM'),
('contact_map_url',      'https://maps.app.goo.gl/od3hUBTfTZ1uNNvn7'),

-- Footer
('footer_title',         'Padre Garcia Polytechnic College'),
('footer_subtitle',      'THE FUTURE BEGINS HERE.'),
('footer_connect_text',  'Connect with us'),
('footer_facebook_link', ''),                            -- EDIT: full Facebook URL

-- Consent + Oath
('consent_title', 'CONSENT'),
('consent_text',  'I hereby certify that all information provided in this application is true and correct. I understand that any false statement or omission may disqualify my application and that the school reserves the right to verify the information I submitted.'),
('oath_title',    'OATH'),
('oath_text',     'I promise to abide by the rules and regulations of Padre Garcia Polytechnic College, to uphold its values, and to pursue my studies with honesty, integrity, and dedication.'),

-- Application page sidebar
('sidebar_info_title',    'Important Information'),
('sidebar_info_1',        'Applications are processed on a first-come, first-served basis.'),
('sidebar_info_2',        'Make sure all required documents are complete and valid to avoid delays.'),
('sidebar_info_3',        'Keep your email address active. Updates and announcements are sent through email.'),
('sidebar_contact_title', 'Need Help?'),
('sidebar_phone_label',   'Phone'),
('sidebar_email_label',   'Email'),
('sidebar_email_value',   'polytechniccollegepadregarcia@gmail.com'),
('sidebar_hours_label',   'Office Hours'),
('sidebar_hours_value',   'Monday - Friday, 8:00 AM - 5:00 PM'),

-- Requirements header + status messages
('requirements_header_text', 'Please prepare the following:'),
('status_msg_pending',       'Your application has been received and is awaiting review.'),
('status_msg_review',        'Your application is currently being reviewed by our admissions staff.'),
('status_msg_approved',      'Your application has been approved.'),
('status_msg_scheduled',     'Your entrance exam has been scheduled. Please check your email for details.'),
('status_msg_rejected',      'Your application was not approved. Please contact the admissions office for assistance.'),
('status_msg_passed',        'Congratulations! You passed the entrance exam. Please proceed to enrollment.'),
('status_msg_failed',        'You did not pass the entrance exam. Please contact the admissions office for assistance.'),
('status_msg_enrolling',     'You are now eligible for enrollment. Please complete your enrollment form.'),
('status_msg_enrolled',      'You are officially enrolled. Welcome to PGPC!'),
('status_msg_dropped',       'Your enrollment has been dropped. Please contact the registrar.'),
('status_msg_not_enrolled',  'You are not currently enrolled. Please contact the admissions office.'),

-- About page
('about_hero_title',       'About Padre Garcia Polytechnic College'),
('about_hero_subtitle',    'THE FUTURE BEGINS HERE.'),
('about_hero_type',        'image'),
('about_identity_title',   'Our Identity'),
('about_slogan',           'THE FUTURE BEGINS HERE.'),
('about_vision_text',      'To be a premier polytechnic college that produces competent, values-driven, and globally competitive graduates.'),
('about_mission_text',     'To provide quality, accessible, and relevant technical education that empowers students to become productive citizens and community leaders.'),
('about_core_values',      'Integrity, Excellence, Service, and Commitment'),
('community_title',        'Community Engagement'),
('community_text',         'Padre Garcia Polytechnic College actively partners with the local community through extension programs, outreach activities, and industry linkages that create meaningful opportunities for our students and the people we serve.'),
('president_name',         'President''s Name'),          -- EDIT
('president_role',         'College President'),
('president_desc',         'Leading Padre Garcia Polytechnic College in its mission to provide accessible and quality education for every learner.')

ON DUPLICATE KEY UPDATE content_value = VALUES(content_value);

-- =========================================================
-- SYSTEM SETTINGS (toggles)
-- =========================================================
INSERT INTO system_settings (setting_key, setting_value) VALUES
('admission_open_new',        'true'),
('admission_open_old',        'true'),
('enable_account_creation',   'true'),
('registration_open',         'true'),
('maintenance_mode',          '0'),
('email_trigger_student',     'true'),
('email_trigger_admin',       'true'),
('email_trigger_notes',       'true'),
('email_trigger_announcements','true'),
('issuance_of_receipt',       'true')
ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value);

-- =========================================================
-- SOCIAL MEDIA LINKS (only inserts when the table is empty)
-- =========================================================
INSERT INTO social_media_links (platform_name, url, icon_class)
SELECT 'Facebook', 'https://www.facebook.com/pgpc', 'fab fa-facebook-f'
WHERE NOT EXISTS (SELECT 1 FROM social_media_links);

-- =========================================================
-- STATUS REQUIREMENTS (example rows, only when none exist)
-- =========================================================
INSERT INTO status_requirements (status_key, requirement_text)
SELECT * FROM (
    SELECT 'Pending' AS status_key, 'Valid ID (front and back)' AS requirement_text
    UNION ALL SELECT 'Pending', 'Report of Grades / Transcript of Records'
    UNION ALL SELECT 'Pending', 'Certificate of Good Moral Character'
    UNION ALL SELECT 'Enrolling', 'Original copy of Report of Grades'
    UNION ALL SELECT 'Enrolling', 'Medical Certificate'
) AS defaults
WHERE NOT EXISTS (SELECT 1 FROM status_requirements);

-- =========================================================
-- SEED ROWS OF THE MIGRATIONS (defaults; nothing is changed when a row exists)
-- =========================================================
INSERT IGNORE INTO enrollment_checklist_requirements (`code`, `label`, `description`, `kind`, `approver_roles`, `applies_to`, `is_required`, `is_active`, `sort_order`, `updated_by`, `updated_at`) VALUES
('down_payment', 'Down Payment', 'Checked automatically when the Cashier records this term''s enrollment down payment (at least the required minimum). Un-checked when it is reversed. A deferral shows as Deferred.', 'down_payment', 'cashier', 'all', 0, 1, 25, 'migration 0023', NOW());

INSERT IGNORE INTO form_field_settings (`form_key`, `field_key`, `is_visible`, `is_required`, `is_editable`, `sort_order`, `updated_by`, `updated_at`) VALUES
('admission', 'section:personal', 1, 0, 1, 0, 'migration 0024', NOW()),
('admission', 'section:family', 1, 0, 1, 100, 'migration 0024', NOW()),
('admission', 'section:education', 1, 0, 1, 200, 'migration 0024', NOW()),
('admission', 'program_choice', 1, 1, 1, 10, 'migration 0024', NOW()),
('admission', 'last_name', 1, 1, 1, 20, 'migration 0024', NOW()),
('admission', 'first_name', 1, 1, 1, 30, 'migration 0024', NOW()),
('admission', 'middle_name', 1, 0, 1, 40, 'migration 0024', NOW()),
('admission', 'date_of_birth', 1, 1, 1, 50, 'migration 0024', NOW()),
('admission', 'place_of_birth', 1, 1, 1, 60, 'migration 0024', NOW()),
('admission', 'sex', 1, 1, 1, 70, 'migration 0024', NOW()),
('admission', 'civil_status', 1, 1, 1, 80, 'migration 0024', NOW()),
('admission', 'mobile_number', 1, 1, 1, 90, 'migration 0024', NOW()),
('admission', 'email_address', 1, 1, 1, 100, 'migration 0024', NOW()),
('admission', 'permanent_address', 1, 1, 1, 110, 'migration 0024', NOW()),
('admission', 'permanent_address_postal_code', 1, 1, 1, 120, 'migration 0024', NOW()),
('admission', 'religion', 1, 1, 1, 130, 'migration 0024', NOW()),
('admission', 'citizenship', 1, 1, 1, 140, 'migration 0024', NOW()),
('admission', 'cultural_minority_group', 1, 1, 1, 150, 'migration 0024', NOW()),
('admission', 'physical_disability', 1, 1, 1, 160, 'migration 0024', NOW()),
('admission', 'average_family_income', 1, 1, 1, 170, 'migration 0024', NOW()),
('admission', 'father', 1, 0, 1, 180, 'migration 0024', NOW()),
('admission', 'mother', 1, 0, 1, 190, 'migration 0024', NOW()),
('admission', 'guardian_name', 1, 1, 1, 200, 'migration 0024', NOW()),
('admission', 'guardian_occupation', 1, 1, 1, 210, 'migration 0024', NOW()),
('admission', 'guardian_company_address', 1, 1, 1, 220, 'migration 0024', NOW()),
('admission', 'guardian_contact_number', 1, 1, 1, 230, 'migration 0024', NOW()),
('admission', 'senior_high_school', 1, 1, 1, 240, 'migration 0024', NOW()),
('admission', 'senior_high_school_address', 1, 1, 1, 250, 'migration 0024', NOW()),
('admission', 'senior_high_school_track_strand', 1, 1, 1, 260, 'migration 0024', NOW()),
('admission', 'shs_years', 1, 1, 1, 270, 'migration 0024', NOW()),
('admission', 'tertiary', 1, 0, 1, 280, 'migration 0024', NOW()),
('enrollment', 'section:inv_personal', 1, 0, 1, 0, 'migration 0024', NOW()),
('enrollment', 'section:inv_education', 1, 0, 1, 100, 'migration 0024', NOW()),
('enrollment', 'section:inv_family', 1, 0, 1, 200, 'migration 0024', NOW()),
('enrollment', 'section:inv_other', 1, 0, 1, 300, 'migration 0024', NOW()),
('enrollment', 'gender', 1, 1, 1, 10, 'migration 0024', NOW()),
('enrollment', 'age', 1, 0, 1, 20, 'migration 0024', NOW()),
('enrollment', 'religion', 1, 1, 1, 30, 'migration 0024', NOW()),
('enrollment', 'complete_address', 1, 1, 1, 40, 'migration 0024', NOW()),
('enrollment', 'mobile_number', 1, 1, 1, 50, 'migration 0024', NOW()),
('enrollment', 'facebook_account', 1, 0, 1, 60, 'migration 0024', NOW()),
('enrollment', 'interest_hobbies', 1, 0, 1, 70, 'migration 0024', NOW()),
('enrollment', 'health_condition', 1, 0, 1, 80, 'migration 0024', NOW()),
('enrollment', 'pre_elementary', 1, 0, 1, 90, 'migration 0024', NOW()),
('enrollment', 'elementary', 1, 0, 1, 100, 'migration 0024', NOW()),
('enrollment', 'secondary', 1, 0, 1, 110, 'migration 0024', NOW()),
('enrollment', 'vocational', 1, 0, 1, 120, 'migration 0024', NOW()),
('enrollment', 'father_name', 1, 1, 1, 130, 'migration 0024', NOW()),
('enrollment', 'father_age', 1, 0, 1, 140, 'migration 0024', NOW()),
('enrollment', 'father_status', 1, 1, 1, 150, 'migration 0024', NOW()),
('enrollment', 'father_education', 1, 0, 1, 160, 'migration 0024', NOW()),
('enrollment', 'father_occupation', 1, 1, 1, 170, 'migration 0024', NOW()),
('enrollment', 'father_contact', 1, 0, 1, 180, 'migration 0024', NOW()),
('enrollment', 'mother_name', 1, 1, 1, 190, 'migration 0024', NOW()),
('enrollment', 'mother_age', 1, 0, 1, 200, 'migration 0024', NOW()),
('enrollment', 'mother_status', 1, 1, 1, 210, 'migration 0024', NOW()),
('enrollment', 'mother_education', 1, 0, 1, 220, 'migration 0024', NOW()),
('enrollment', 'mother_occupation', 1, 1, 1, 230, 'migration 0024', NOW()),
('enrollment', 'mother_contact', 1, 0, 1, 240, 'migration 0024', NOW()),
('enrollment', 'parents_marital_status', 1, 1, 1, 250, 'migration 0024', NOW()),
('enrollment', 'number_of_children', 1, 1, 1, 260, 'migration 0024', NOW()),
('enrollment', 'number_of_brothers', 1, 0, 1, 270, 'migration 0024', NOW()),
('enrollment', 'number_of_sisters', 1, 0, 1, 280, 'migration 0024', NOW()),
('enrollment', 'guardian', 1, 0, 1, 290, 'migration 0024', NOW()),
('enrollment', 'family_income', 1, 1, 1, 300, 'migration 0024', NOW()),
('enrollment', 'favorites', 1, 0, 1, 310, 'migration 0024', NOW()),
('enrollment', 'family_description', 1, 0, 1, 320, 'migration 0024', NOW()),
('enrollment', 'emergency_contact', 1, 1, 1, 330, 'migration 0024', NOW()),
('uploads', 'section:admission_docs', 1, 0, 1, 0, 'migration 0024', NOW()),
('uploads', 'section:enrollment_docs', 1, 0, 1, 100, 'migration 0024', NOW()),
('uploads', 'photo', 1, 0, 1, 10, 'migration 0024', NOW()),
('uploads', 'shs_diploma_file_input', 1, 1, 1, 20, 'migration 0024', NOW()),
('uploads', 'shs_card_file_input', 1, 1, 1, 30, 'migration 0024', NOW()),
('uploads', 'birth_certificate_file_input', 1, 1, 1, 40, 'migration 0024', NOW()),
('uploads', 'pwd_id_file_input', 1, 1, 1, 50, 'migration 0024', NOW()),
('uploads', 'enrollment_shs_card_file_input', 1, 0, 1, 60, 'migration 0024', NOW()),
('uploads', 'enrollment_shs_diploma_file_input', 1, 0, 1, 70, 'migration 0024', NOW()),
('uploads', 'enrollment_good_moral_file_input', 1, 0, 1, 80, 'migration 0024', NOW()),
('uploads', 'enrollment_psa_birth_file_input', 1, 0, 1, 90, 'migration 0024', NOW()),
('uploads', 'enrollment_photos_2x2_file_input', 1, 0, 1, 100, 'migration 0024', NOW()),
('uploads', 'enrollment_entrance_fee_proof_file_input', 1, 0, 1, 110, 'migration 0024', NOW()),
('uploads', 'enrollment_voters_id_file_input', 1, 0, 1, 120, 'migration 0024', NOW()),
('uploads', 'enrollment_cbs_file_input', 1, 0, 1, 130, 'migration 0024', NOW()),
('uploads', 'enrollment_brgy_cert_file_input', 1, 0, 1, 140, 'migration 0024', NOW());

INSERT IGNORE INTO grading_formulas (`id`, `version_no`, `effective_term_id`, `definition`, `reason`, `created_by`, `created_at`) VALUES
(1, 1, NULL, '{"components": {"prelim": {"quiz": 20.0, "recitation": 20.0, "activity": 10.0, "exam": 50.0}, "midterm": {"quiz": 20.0, "recitation": 10.0, "activity": 20.0, "exam": 50.0}, "finals": {"quiz": 20.0, "recitation": 20.0, "activity": 10.0, "exam": 50.0}}, "standing": {"prelim": 50.0, "midterm": 50.0}, "final": {"standing": 60.0, "finals": 40.0}, "scale": [[96, 1.0], [92, 1.25], [88, 1.5], [84, 1.75], [80, 2.0], [75, 2.25], [70, 2.5], [65, 2.75], [60, 3.0], [0, 5.0]]}', 'The formula that was written in the program before 2026-12-H', 'migration 0036', NOW());

INSERT IGNORE INTO system_settings (`setting_key`, `setting_value`) VALUES
('admission_form_editable', '1'),
('cr3_effective_from', DATE_FORMAT(CONVERT_TZ(UTC_TIMESTAMP(), '+00:00', '+08:00'), '%Y-%m-%d %H:%i:%s')),
('enrollment_form_editable', '1');

COMMIT;

-- =====================================================================
--  OPTIONAL (uncomment and edit if you want them pre-created)
-- =====================================================================
-- Active school year / semester (the app creates these from the admin UI too):
INSERT INTO academic_terms (year_name, semester, is_active, max_units)
  VALUES ('2025-2026', '1st Semester', 1, 26);
INSERT INTO grading_settings (active_school_year, active_semester)
  VALUES ('2025-2026', '1st Semester');
--
-- Accounts are normally NOT inserted by hand: passwords must be hashed.
-- To pre-create one, generate the hash first:
--   python -c "from werkzeug.security import generate_password_hash as g; print(g('<choose-a-strong-password>', method='pbkdf2:sha256'))"
-- INSERT INTO users (username, email, password_hash, role, status, full_name, `system`, can_edit)
--   VALUES ('admin', 'admin@example.com', '<PASTE_HASH>', 'admin', 'active', 'System Administrator', 'admission', 1);
