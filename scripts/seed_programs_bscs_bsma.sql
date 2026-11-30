-- =============================================================================
-- BSCS and BSMA objectives and career opportunities
-- Run once against the PGPC database. Replaces the existing objectives/careers
-- of these two programs only (the DELETE lines).
-- =============================================================================
SET NAMES utf8mb4;

-- Check that both programs exist first:
SELECT program_id, title FROM programs WHERE program_id IN ('bscs', 'bsma');

START TRANSACTION;

-- -----------------------------------------------------------------------------
-- BSCS
-- -----------------------------------------------------------------------------
SET @program_id = (SELECT program_id FROM programs WHERE program_id = 'bscs' LIMIT 1);

DELETE FROM program_objectives WHERE program_id = @program_id;
DELETE FROM program_careers    WHERE program_id = @program_id;

INSERT INTO program_objectives (program_id, objective_text) VALUES
(@program_id, 'Apply core computer science concepts, algorithms, and data structures to solve real-world problems.'),
(@program_id, 'Design, develop, test, and maintain software applications using modern programming languages and tools.'),
(@program_id, 'Analyze user requirements and translate them into functional software and system designs.'),
(@program_id, 'Build responsive web applications using current front-end and back-end technologies.'),
(@program_id, 'Develop mobile applications for Android and other mobile platforms.'),
(@program_id, 'Design, implement, and manage relational and non-relational databases.'),
(@program_id, 'Apply information assurance and security principles to protect systems and data.'),
(@program_id, 'Analyze, configure, and troubleshoot computer networks and communication systems.'),
(@program_id, 'Apply artificial intelligence and machine learning techniques to data-driven problems.'),
(@program_id, 'Collect, clean, analyze, and visualize data to support decision-making.'),
(@program_id, 'Apply software engineering principles and project management practices to deliver quality systems.'),
(@program_id, 'Use object-oriented and structured programming paradigms appropriately.'),
(@program_id, 'Evaluate algorithmic complexity and optimize solutions for performance.'),
(@program_id, 'Design human-computer interactions that are usable, accessible, and user-centered.'),
(@program_id, 'Apply parallel and distributed computing concepts to build scalable systems.'),
(@program_id, 'Demonstrate understanding of operating systems, computer architecture, and systems software.'),
(@program_id, 'Apply cybersecurity principles and ethical hacking techniques to defend systems.'),
(@program_id, 'Use emerging technologies responsibly and adapt to rapid changes in computing.'),
(@program_id, 'Conduct research and apply scientific methods to investigate computing problems.'),
(@program_id, 'Demonstrate ethical, legal, and professional responsibility in computing practice.'),
(@program_id, 'Communicate technical concepts clearly through written, oral, and visual forms.'),
(@program_id, 'Collaborate effectively in multidisciplinary and culturally diverse teams.'),
(@program_id, 'Demonstrate critical thinking and problem-solving skills in computing contexts.'),
(@program_id, 'Apply sustainable and socially responsible practices in technology development.'),
(@program_id, 'Demonstrate lifelong learning and continuous professional development.');

INSERT INTO program_careers (program_id, career_text) VALUES
(@program_id, 'Software Developer'),
(@program_id, 'Software Engineer'),
(@program_id, 'Web Developer'),
(@program_id, 'Mobile Application Developer'),
(@program_id, 'Front-End Developer'),
(@program_id, 'Back-End Developer'),
(@program_id, 'Full-Stack Developer'),
(@program_id, 'System Analyst'),
(@program_id, 'Systems Engineer'),
(@program_id, 'Business Analyst'),
(@program_id, 'Data Scientist'),
(@program_id, 'Data Analyst'),
(@program_id, 'Data Engineer'),
(@program_id, 'Machine Learning Engineer'),
(@program_id, 'Artificial Intelligence Specialist'),
(@program_id, 'Database Administrator'),
(@program_id, 'Database Developer'),
(@program_id, 'Cybersecurity Specialist'),
(@program_id, 'Information Security Analyst'),
(@program_id, 'Network Administrator'),
(@program_id, 'Network Engineer'),
(@program_id, 'IT Support Specialist'),
(@program_id, 'DevOps Engineer'),
(@program_id, 'Quality Assurance Engineer'),
(@program_id, 'IT Project Manager');

-- -----------------------------------------------------------------------------
-- BSMA
-- -----------------------------------------------------------------------------
SET @program_id = (SELECT program_id FROM programs WHERE program_id = 'bsma' LIMIT 1);

DELETE FROM program_objectives WHERE program_id = @program_id;
DELETE FROM program_careers    WHERE program_id = @program_id;

INSERT INTO program_objectives (program_id, objective_text) VALUES
(@program_id, 'Apply financial accounting, management accounting, and auditing principles in business decisions.'),
(@program_id, 'Prepare and analyze financial statements in accordance with accounting standards.'),
(@program_id, 'Apply cost accounting concepts and techniques for planning and control.'),
(@program_id, 'Develop budgets and financial forecasts to support organizational goals.'),
(@program_id, 'Analyze financial information to support strategic business decisions.'),
(@program_id, 'Apply management accounting tools for performance measurement and evaluation.'),
(@program_id, 'Demonstrate understanding of taxation principles and business tax compliance.'),
(@program_id, 'Apply internal control and risk management concepts in organizations.'),
(@program_id, 'Conduct internal audits and assess compliance with policies and regulations.'),
(@program_id, 'Demonstrate understanding of corporate governance and business ethics.'),
(@program_id, 'Apply financial management principles in resource allocation and investment decisions.'),
(@program_id, 'Analyze financial markets and financial instruments.'),
(@program_id, 'Prepare and interpret management reports for decision-making.'),
(@program_id, 'Apply cost-volume-profit analysis and variance analysis.'),
(@program_id, 'Demonstrate understanding of accounting information systems.'),
(@program_id, 'Use accounting software and digital tools for financial reporting.'),
(@program_id, 'Apply statistical and quantitative methods to business problems.'),
(@program_id, 'Conduct accounting and business research.'),
(@program_id, 'Demonstrate understanding of business laws and regulatory frameworks.'),
(@program_id, 'Apply strategic management concepts in business planning.'),
(@program_id, 'Analyze business combinations and consolidated financial statements.'),
(@program_id, 'Demonstrate understanding of government and non-profit accounting.'),
(@program_id, 'Apply valuation methods in business and asset valuation.'),
(@program_id, 'Develop performance management systems.'),
(@program_id, 'Apply sustainability and strategic audit concepts.'),
(@program_id, 'Analyze managerial accounting issues and recommend solutions.'),
(@program_id, 'Demonstrate understanding of international business and trade.'),
(@program_id, 'Apply project management principles in accounting projects.'),
(@program_id, 'Communicate financial information effectively to stakeholders.'),
(@program_id, 'Demonstrate ethical and professional conduct in accounting practice.'),
(@program_id, 'Apply professional skepticism and due care in auditing.'),
(@program_id, 'Demonstrate understanding of accounting standards and conceptual frameworks.'),
(@program_id, 'Analyze economic development and its impact on business.'),
(@program_id, 'Apply operations management and total quality management concepts.'),
(@program_id, 'Demonstrate understanding of human behavior in organizations.'),
(@program_id, 'Apply strategic cost management techniques.'),
(@program_id, 'Evaluate business performance using financial and non-financial measures.'),
(@program_id, 'Demonstrate understanding of innovation and strategy formulation.'),
(@program_id, 'Apply financial technology and digital transformation in accounting.'),
(@program_id, 'Demonstrate lifelong learning and professional development in management accounting.');

INSERT INTO program_careers (program_id, career_text) VALUES
(@program_id, 'Management Accountant'),
(@program_id, 'Financial Analyst'),
(@program_id, 'Budget Analyst'),
(@program_id, 'Budget Officer'),
(@program_id, 'Cost Accountant'),
(@program_id, 'Cost Analyst'),
(@program_id, 'Internal Auditor'),
(@program_id, 'External Auditor'),
(@program_id, 'Audit Manager'),
(@program_id, 'Compliance Officer'),
(@program_id, 'Risk Analyst'),
(@program_id, 'Financial Controller'),
(@program_id, 'Finance Manager'),
(@program_id, 'Accounting Manager'),
(@program_id, 'Chief Financial Officer'),
(@program_id, 'Treasury Analyst'),
(@program_id, 'Credit Analyst'),
(@program_id, 'Investment Analyst'),
(@program_id, 'Portfolio Analyst'),
(@program_id, 'Tax Analyst'),
(@program_id, 'Tax Consultant'),
(@program_id, 'Tax Manager'),
(@program_id, 'Business Consultant'),
(@program_id, 'Management Consultant'),
(@program_id, 'Business Analyst'),
(@program_id, 'Financial Planning Analyst'),
(@program_id, 'Strategic Planner'),
(@program_id, 'Performance Management Analyst'),
(@program_id, 'Forensic Accountant'),
(@program_id, 'Accounting Information Systems Analyst'),
(@program_id, 'Financial Reporting Specialist'),
(@program_id, 'Government Accountant'),
(@program_id, 'Public Sector Financial Analyst'),
(@program_id, 'Revenue Officer'),
(@program_id, 'Procurement Officer'),
(@program_id, 'Project Accountant'),
(@program_id, 'Payroll Officer'),
(@program_id, 'Accounting Instructor'),
(@program_id, 'Financial Educator or Trainer');

COMMIT;

-- Verify
SELECT 'bscs objectives' AS section, COUNT(*) AS total
FROM program_objectives WHERE program_id = 'bscs'
UNION ALL
SELECT 'bscs careers', COUNT(*) FROM program_careers WHERE program_id = 'bscs'
UNION ALL
SELECT 'bsma objectives', COUNT(*) FROM program_objectives WHERE program_id = 'bsma'
UNION ALL
SELECT 'bsma careers', COUNT(*) FROM program_careers WHERE program_id = 'bsma';
