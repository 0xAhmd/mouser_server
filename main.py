#!/usr/bin/env python3
"""
Enhanced PC Mouse & Keyboard Control Server for Ubuntu
Main application entry point - with improved file transfer support
Replace: server-side/main.py
"""

from flask import Flask
import sys
from config.settings import Config
from routes.mouse_routes import mouse_bp
from routes.keyboard_routes import keyboard_bp
from routes.gesture_routes import gesture_bp
from routes.status_routes import status_bp
from routes.file_transfer_routes import transfer_bp
from routes.file_transfer_routes import pc_transfer_bp
from utils.logger import setup_logger
from utils.network_utils import print_server_info

def create_app():
    """Create and configure Flask application"""
    app = Flask(__name__)
    app.config.from_object(Config)
    
    # Set max content length for file uploads (500MB)
    app.config['MAX_CONTENT_LENGTH'] = 500 * 1024 * 1024
    
    # Configure for better file transfer handling
    app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 0  # Disable caching
    app.config['MAX_CONTENT_PATH'] = 500 * 1024 * 1024  # 500MB
    
    # Disable request size limit warnings
    import werkzeug
    werkzeug.serving.WSGIRequestHandler.protocol_version = "HTTP/1.1"
    
    # Register blueprints
    app.register_blueprint(mouse_bp)
    app.register_blueprint(keyboard_bp)
    app.register_blueprint(gesture_bp)
    app.register_blueprint(status_bp)
    app.register_blueprint(transfer_bp)      # Phone to PC uploads
    app.register_blueprint(pc_transfer_bp)   # PC to Phone downloads
    
    # Add after request handler to set proper headers
    @app.after_request
    def after_request(response):
        # Add headers to prevent connection issues during file transfers
        if '/pc-transfer/download-file/' in str(response.headers.get('Content-Type', '')):
            response.headers['Connection'] = 'keep-alive'
            response.headers['Keep-Alive'] = 'timeout=300, max=100'
        return response
    
    return app

def main():
    """Main application entry point"""
    # Setup logging
    logger = setup_logger()
    
    # Create Flask app
    app = create_app()
    
    # Print server information
    print_server_info()
    
    try:
        # Run with threaded=True for better concurrent connection handling
        app.run(
            host=Config.HOST,
            port=Config.PORT,
            debug=Config.DEBUG,
            threaded=True,
            use_reloader=False,
            # Increase request timeout for large file transfers
            request_handler=None  # Use default handler with our config
        )
    except KeyboardInterrupt:
        logger.info("Shutting down server...")
        sys.exit(0)
    except Exception as e:
        logger.error(f"Error starting server: {e}")
        sys.exit(1)

if __name__ == '__main__':
    main()