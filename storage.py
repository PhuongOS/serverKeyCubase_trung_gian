from firebase_admin import storage as admin_storage

class BucketProxy:
    """A proxy object that delays the call to admin_storage.bucket() 
    until an attribute (like 'blob') is accessed. 
    This ensures firebase_admin.initialize_app() has been called."""
    
    def __init__(self, bucket_name=None):
        self.bucket_name = bucket_name
        self._bucket = None

    @property
    def internal_bucket(self):
        if self._bucket is None:
            # You can customize the bucket name here if needed
            # Default is <project_id>.appspot.com
            self._bucket = admin_storage.bucket(self.bucket_name)
        return self._bucket

    def __getattr__(self, name):
        return getattr(self.internal_bucket, name)

# This allows 'import storage' and 'storage.bucket.blob()' to work
# as long as the bucket name is correct or specified in initialize_app.
# Based on .env, the project ID is 'pls-key'.
bucket = BucketProxy("pls-key.appspot.com")
