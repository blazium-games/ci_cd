# Use the official Nginx image from AWS Public ECR mirror so Docker Hub
# Organization Access Tokens (scoped to pushing org images) do not fail with
# 401 Unauthorized when resolving docker.io/library/nginx.
FROM public.ecr.aws/docker/library/nginx:latest

# Copy custom Nginx configuration file to replace the default config
COPY nginx/nginx.conf /etc/nginx/nginx.conf

# Copy all content from the "static" folder to Nginx's HTML directory
COPY static/ /usr/share/nginx/html/

# Expose port 8080 to the Docker host
EXPOSE 8080

# Start Nginx
CMD ["nginx", "-g", "daemon off;"]
